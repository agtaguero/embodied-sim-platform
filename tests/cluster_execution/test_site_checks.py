"""Generate a complete Job batch from simulated staging and replay the publisher's acceptance checks."""
from copy import deepcopy
import json

import pytest

from scripts.dev import image_promotion as images, plan_site_checks as planner
from . import test_site_promotion as chain

batch, stage, site, station, trial = chain.batch, chain.stage, chain.site, chain.station, chain.trial
ROLE, CONTAINER = planner.checks.ROLE, planner.checks.CONTAINER
EXAMPLE = "fixture-private-parameter"


def template():
    helper = dict(name="observer", image="images.invalid/peer@sha256:" + "3" * 64, args=[EXAMPLE])
    target = dict(name="test", resources={"limits": {"cpu": "1"}})
    pod = dict(containers=[helper, target], restartPolicy="Never", automountServiceAccountToken=False)
    return dict(apiVersion="batch/v1", kind="Job", metadata={"annotations": {CONTAINER: "test"}},
                spec=dict(backoffLimit=0, template=dict(spec=pod)))


@pytest.fixture
def before(trial, tmp_path_factory):
    folder = tmp_path_factory.mktemp("private") / "drafts"
    folder.mkdir(mode=0o700)
    trial.output = folder / "checks.json"
    w = trial.station
    trial.args = ["--site", w.settings, "--plan", trial.file, "--plan-sha256", trial.token,
                  "--accepted-values", w.values, "--from", "r2", "--output", trial.output]
    trial.templates = {}
    for role, receipt in trial.receipts.items():
        trial.stage(role)
        doc = folder / (role + ".json")
        trial.templates[role] = doc
        trial.args.extend(["--role", role, receipt, *chain.write(doc, template())])
    trial.args = list(map(str, trial.args))
    return trial


def check_replay(case, role, original):
    job = deepcopy(original)
    meta, pod = job["metadata"], job["spec"]["template"]
    meta.update(uid="job-" + role)
    job.update(status=dict(succeeded=1, conditions=[{"type": "Complete", "status": "True"}]))
    pod = deepcopy(pod)
    pod["metadata"].update(namespace=meta["namespace"], uid="pod-" + role,
                           ownerReferences=[dict(kind="Job", name=meta["name"], controller=True, uid=meta["uid"])])
    digest = case.plan["images"][role]
    status = dict(name="test", imageID=digest, state={"terminated": {"exitCode": 0}})
    pod.update(status=dict(phase="Succeeded", containerStatuses=[status]))
    stage_input = case.jobs[role]
    proof = images.acceptance_pods(
        job, [pod], case.site["qualificationNamespace"], meta["name"], role, stage_input["image"], {digest},
        plan_sha256=case.token, stage_sha256=stage_input["annotations"][images.QUALIFICATION_STAGE],
        command_sha256=planner.release.fingerprint(case.site["qualificationCommands"][role]),
    )
    assert proof["podUID"] == "pod-" + role


def test_drafts_match_each_stage_and_completed_job_without_calling_site_tools(before, monkeypatch, capsys):
    case = before
    for name in ["client", "command_json", "stage", "qualify", "live_readback"]:
        monkeypatch.setattr(images, name, lambda *_a, **_kw: pytest.fail("unexpected external operation"))
    planner.main(case.args)
    shown = capsys.readouterr().out
    assert EXAMPLE not in shown and "/app/check" not in shown and "invalid" not in shown
    result = json.loads(shown)
    assert not result["deployed"] and not result["qualified"] and not result["submitted"]
    assert result["output_sha256"] == chain.pin(case.output)[1] and case.output.stat().st_mode & 0o077 == 0
    drafts = json.loads(case.output.read_bytes())["jobs"]
    assert set(drafts) == set(case.receipts)
    for role, job in drafts.items():
        assert job["metadata"]["labels"][ROLE] == role
        assert result["roles"][role]["job"] == job["metadata"]["name"]
        pod = job["spec"]["template"]
        assert pod["metadata"]["annotations"] == case.jobs[role]["annotations"]
        peer, selected = pod["spec"]["containers"]
        assert peer == template()["spec"]["template"]["spec"]["containers"][0]
        assert selected["image"] == case.jobs[role]["image"]
        assert selected["resources"] == {"limits": {"cpu": "1"}}
        assert selected["command"] == ["/app/check"] and selected["args"] == [role]
        check_replay(case, role, job)
    stat = case.output.stat()
    planner.main(case.args)
    assert json.loads(capsys.readouterr().out) == result and case.output.stat().st_ino == stat.st_ino
    assert not case.pending.exists() and not case.formal.copies


@pytest.mark.parametrize("fault", ["missing", "duplicate", "swap", "template", "values", "site", "retired",
                                   "restaged", "obsolete", "conflict", "ledger"])
def test_check_inputs_are_reverified_and_outputs_never_overwritten(before, capsys, fault):
    case, args = before, before.args
    role = next(iter(case.receipts))
    index = args.index("--role")
    previous = None
    if fault == "missing":
        del args[index:index+5]
    elif fault == "duplicate":
        args.extend(args[index:index+5])
    elif fault == "swap":
        args[index+2] = args[index+7]
    elif fault in {"template", "values", "site"}:
        changed = {"template": case.templates[role], "values": case.station.values, "site": case.station.settings}[fault]
        changed.write_text(EXAMPLE)
    elif fault in {"retired", "restaged", "obsolete"}:
        path = images._candidate_path(case.site, chain.ledger.read(case.receipts[role]))
        record = chain.ledger.read(path)
        if fault == "retired":
            record["retireLocal"] = True
        elif fault == "obsolete":
            record["plannedRevision"] = "r4"
        else:
            record["deliveryPlanSha256"] = "0" * 64
        chain.write(path, record)
    elif fault == "ledger":
        args[args.index("--output") + 1] = str(case.base / "unexpected.json")
    else:
        previous = b"preserve"
        case.output.write_bytes(previous)
    with pytest.raises(SystemExit, match="2"):
        planner.main(args)
    output = capsys.readouterr()
    assert not output.out and EXAMPLE not in output.err
    assert not (case.base / "unexpected.json").exists()
    assert (case.output.read_bytes() if case.output.exists() else None) == previous


def test_restage_changes_only_the_corresponding_job_and_requires_a_new_output(before, capsys):
    case = before
    planner.main(case.args)
    old = case.output.read_bytes()
    first = json.loads(old)["jobs"]
    role, other = case.receipts
    path = images._candidate_path(case.site, chain.ledger.read(case.receipts[role]))
    chain.write(path, dict(chain.ledger.read(path), retireLocal=True))
    inputs = case.stage(role)
    with pytest.raises(SystemExit, match="2"):
        planner.main(case.args)
    assert case.output.read_bytes() == old
    target = case.output.with_name("second.json")
    case.args[case.args.index("--output") + 1] = str(target)
    planner.main(case.args)
    second = json.loads(target.read_bytes())["jobs"]
    assert second[other] == first[other]
    assert second[role]["metadata"]["name"] != first[role]["metadata"]["name"]
    assert second[role]["spec"]["template"]["metadata"]["annotations"] == inputs["annotations"]
    assert not case.pending.exists() and not case.formal.copies
    assert EXAMPLE not in capsys.readouterr().err


@pytest.mark.parametrize("fault", ["metadata", "annotation", "selector", "container", "init", "peer", "command",
                                   "image", "namespace", "old", "restart"])
def test_templates_cannot_replace_a_frozen_binding_or_reuse_an_observation(fault):
    job = template()
    pod = job["spec"]["template"]
    spec = pod["spec"]
    if fault == "metadata":
        job["metadata"]["uid"] = "existing"
    elif fault == "namespace":
        job["metadata"]["namespace"] = "other"
    elif fault == "annotation":
        pod["metadata"] = {"annotations": {images.QUALIFICATION_PLAN: "a" * 64}}
    elif fault == "selector":
        job["spec"]["selector"] = {}
    elif fault == "container":
        job["metadata"]["annotations"][CONTAINER] = "absent"
    elif fault == "init":
        spec["initContainers"] = [{"name": "test", "image": "old"}]
    elif fault == "peer":
        spec["containers"][0]["image"] = "images.invalid/test:latest"
    elif fault == "old":
        job["metadata"]["labels"] = {ROLE: "other"}
    elif fault == "restart":
        spec["restartPolicy"] = "Always"
    else:
        spec["containers"][1][fault] = "override"
    with pytest.raises(ValueError):
        planner._template(job, "worker-data", {}, "", {images.QUALIFICATION_PLAN: "a" * 64})
