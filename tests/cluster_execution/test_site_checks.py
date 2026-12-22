"""Generate a complete Job batch from simulated staging and replay the publisher's acceptance checks."""
from copy import deepcopy
import json
import sys

import pytest

from scripts.dev import image_promotion as images, manage_release_images, plan_site_checks as planner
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


def _live(role, draft):
    """A complete API readback, including defaults that are absent in the submitted template."""
    job = deepcopy(draft)
    name, uid = job["metadata"]["name"], "job-" + role
    job["metadata"]["uid"] = uid
    job["status"] = dict(succeeded=1, conditions=[dict(type="Complete", status="True")])
    labels = {"batch.kubernetes.io/controller-uid": uid}
    job["spec"].update(parallelism=1, completions=1, completionMode="NonIndexed", suspend=False,
                       selector=dict(matchLabels=labels), manualSelector=False, podReplacementPolicy="TerminatingOrFailed")
    template = job["spec"]["template"]
    template["metadata"]["labels"].update(labels)
    spec = template["spec"]
    spec.update(dnsPolicy="ClusterFirst", schedulerName="default-scheduler", terminationGracePeriodSeconds=30,
                securityContext={})
    for container in [*spec["containers"], *spec["initContainers"]]:
        container.setdefault("resources", {})
        container.update(imagePullPolicy="IfNotPresent", terminationMessagePath="/dev/termination-log",
                         terminationMessagePolicy="File")
    spec["containers"][1]["resources"]["limits"] = dict(cpu="1000m", memory="1Gi")
    spec["volumes"][0]["emptyDir"]["sizeLimit"] = "1Gi"
    pod = deepcopy(template)
    pod.update(apiVersion="v1", kind="Pod")
    pod["metadata"].update(namespace=job["metadata"]["namespace"], uid="pod-" + role,
                           ownerReferences=[dict(kind="Job", controller=True, name=name, uid=uid)])
    pod["spec"].update(serviceAccount="default", serviceAccountName="default", priority=0, nodeName="cpu",
                       preemptionPolicy="PreemptLowerPriority", enableServiceLinks=True,
                       tolerations=[dict(key="node.kubernetes.io/not-ready", operator="Exists", effect="NoExecute",
                                         tolerationSeconds=300)])
    pod["spec"]["containers"][1]["resources"]["requests"] = dict(cpu="1", memory="1073741824")

    def statuses(key):
        return [dict(name=c["name"], imageID=c["image"], state={"terminated": {"exitCode": 0}})
                for c in spec[key]]

    pod["status"] = dict(phase="Succeeded", containerStatuses=statuses("containers"),
                         initContainerStatuses=statuses("initContainers"))
    return job, dict(apiVersion="v1", kind="List", items=[pod])


@pytest.fixture
def reviewed(before, monkeypatch, capsys):
    case = before
    for path in case.templates.values():
        draft = template()
        spec = draft["spec"]["template"]["spec"]
        spec["containers"][1]["resources"]["limits"]["memory"] = "1024Mi"
        spec["containers"][1]["volumeMounts"] = [dict(name="input", mountPath="/input", readOnly=True)]
        spec["volumes"] = [dict(name="input", emptyDir=dict(sizeLimit="1024Mi"))]
        spec["initContainers"] = [dict(name="init", image="images.invalid/init@sha256:" + "5" * 64)]
        case.args[case.args.index(str(path)) + 1] = chain.write(path, draft)[1]
    planner.main(case.args)
    receipt = json.loads(capsys.readouterr().out)
    case.checks = ["--checks", str(case.output), receipt["output_sha256"]]
    options = list(case.args)
    index = options.index("--output")
    options[index:index+2] = case.checks
    case.argv = ["manage_release_images", "qualify-site-checks", *options]
    monkeypatch.setattr(sys, "argv", case.argv)
    jobs = chain.ledger.read(case.output)["jobs"]
    case.live = {role: _live(role, job) for role, job in jobs.items()}
    case.paths = {role: images.proof_path(case.base, role, case.plan["images"][role]) for role in jobs}
    case.reads = []

    def observe(cmd):
        if cmd[0] != "kubectl" or cmd[5] in case.receipts or cmd[4] == "pods" and "." in cmd[6].partition("=")[2]:
            return case.status(cmd)
        assert cmd[:4] == ["kubectl", "-n", "test-jobs", "get"]
        case.reads.append(cmd)
        for job, listing in case.live.values():
            meta = job["metadata"]
            if cmd[4:] == ["job", meta["name"], "-o", "json"]:
                return deepcopy(job)
            if cmd[4:] == ["pods", "-l", "batch.kubernetes.io/controller-uid=" + meta["uid"], "-o", "json"]:
                return deepcopy(listing)
        pytest.fail("Unexpected site request")

    monkeypatch.setattr(images, "command_json", observe)
    return case


def test_reviewed_batch_across_qualification_reservation_and_promotion(reviewed, capsys):
    case = reviewed
    manage_release_images.main()
    answer = json.loads(capsys.readouterr().out)
    assert answer["qualified"] and not answer["deployed"] and answer["roles"] == sorted(case.receipts)
    assert answer["checks_sha256"] == case.checks[2]
    assert len(case.reads) == 2 * len(case.paths) and not case.formal.copies and not case.pending.exists()
    for role, path in case.paths.items():
        proof = chain.ledger.read(path)
        assert proof["qualificationBatchSha256"] == answer["batch_sha256"]
        assert proof["jobUID"] == "job-" + role and proof["qualificationChecksSha256"] == case.checks[2]
        assert EXAMPLE not in path.read_text()
    with pytest.raises(ValueError, match="qualification batch"):
        case.call("reserve")
    with pytest.raises(ValueError, match="qualification batch"):
        case.call("qualify", next(iter(case.paths)))
    assert not case.pending.exists() and not case.formal.copies
    case.call("reserve", extra=case.checks)
    summary = chain.ledger.read(case.pending)["deliveryQualifications"]
    assert summary["checksSha256"] == case.checks[2] and EXAMPLE not in json.dumps(summary)
    with pytest.raises(ValueError, match="qualification batch"):
        case.call("prepare")
    case.call("prepare", extra=case.checks)
    case.call("promote", extra=case.checks)
    assert case.actions == ["upgrade", "readback", "sweep"] and len(case.reads) == 2 * len(case.paths)
    saved = chain.ledger.read(case.base / "observed-r3.json")
    assert saved["deliveryQualifications"] == summary
    with pytest.raises(ValueError, match="qualification batch"):
        case.call("promote")
    case.call("promote", extra=case.checks)
    assert case.actions.count("upgrade") == 1


@pytest.mark.parametrize("fault", [
    "resource", "peer", "init", "command", "token", "mount", "env", "role", "extra", "peer-status",
    "failed", "selector", "incomplete", "job-settings", "pod-only", "job-only", "reused-uid",
])
def test_last_role_must_match_the_approved_job_and_every_successful_pod(reviewed, fault):
    case = reviewed
    first, last = sorted(case.live)
    job, listing = case.live[last]
    pod = listing["items"][0]
    if fault == "failed":
        pod["status"]["containerStatuses"][1]["state"]["terminated"]["exitCode"] = 1
    elif fault == "peer-status":
        pod["status"]["containerStatuses"][0]["imageID"] = "sha256:" + "7" * 64
    elif fault == "incomplete":
        listing["metadata"] = {"continue": "next"}
    elif fault == "selector":
        job["spec"]["manualSelector"] = True
    elif fault == "job-settings":
        job["spec"]["backoffLimit"] = 3
    elif fault == "job-only":
        job["spec"]["template"]["spec"]["hostPID"] = True
    elif fault == "pod-only":
        extra = deepcopy(pod)
        extra["metadata"]["uid"] += "-second"
        extra["spec"]["containers"][1]["workingDir"] = "/other"
        listing["items"].append(extra)
        job["status"]["succeeded"] = 2
    elif fault == "reused-uid":
        pod["metadata"]["uid"] = "pod-" + first
    else:
        for observed in (job["spec"]["template"], pod):
            spec = observed["spec"]
            helper, target = spec["containers"]
            if fault == "resource":
                target["resources"]["limits"]["cpu"] = "8"
            elif fault == "peer":
                helper["image"] = "images.invalid/other@sha256:" + "3" * 64
            elif fault == "init":
                spec["initContainers"][0]["args"] = ["changed"]
            elif fault == "command":
                target["command"] = ["/bin/true"]
            elif fault == "token":
                spec["automountServiceAccountToken"] = True
            elif fault == "mount":
                target["volumeMounts"][0]["readOnly"] = False
            elif fault == "env":
                target["env"] = [dict(name="CHECK", value="skip")]
            elif fault == "role":
                observed["metadata"]["labels"][ROLE] = first
            else:
                spec["containers"].append(dict(helper, name="other"))
    with pytest.raises(ValueError):
        manage_release_images.main()
    assert len(case.reads) == 4 and not any(path.exists() for path in case.paths.values())
    assert not case.pending.exists() and not case.formal.copies


@pytest.mark.parametrize("fault", ["missing-role", "changed", "restage", "template", "during", "during-checks"])
def test_batch_rereads_pins_and_stage_before_issuing_proofs(reviewed, monkeypatch, fault):
    case = reviewed
    role = next(iter(case.templates))
    path = images._candidate_path(case.site, chain.ledger.read(case.receipts[role]))
    if fault == "missing-role":
        del case.argv[-5:]
    elif fault == "changed":
        draft = chain.ledger.read(case.output)
        draft["roles"][role]["command_sha256"] = "a" * 64
        case.argv[case.argv.index("--checks") + 2] = chain.write(case.output, draft)[1]
    elif fault == "restage":
        chain.write(path, dict(chain.ledger.read(path), retireLocal=True))
        case.stage(role)
    elif fault == "template":
        case.templates[role].write_text("{}")
    else:
        observe = images.job_observations

        def change(*args):
            result = observe(*args)
            if fault == "during":
                chain.write(path, dict(chain.ledger.read(path), retireLocal=True))
            else:
                case.output.write_bytes(case.output.read_bytes() + b" ")
            return result

        monkeypatch.setattr(images, "job_observations", change)
    with pytest.raises(ValueError):
        manage_release_images.main()
    assert len(case.reads) == (4 if fault.startswith("during") else 0)
    assert not any(path.exists() for path in case.paths.values()) and not case.formal.copies


def test_interrupted_batch_cannot_use_a_manual_tail_and_retry_keeps_original_uids(reviewed, monkeypatch):
    case = reviewed
    first, last = sorted(case.paths)
    case.call("qualify", last)
    original = case.paths[last].read_bytes()
    write = chain.ledger.write

    def interrupt(path, record):
        if path == case.paths[last]:
            raise OSError("interrupted")
        write(path, record)

    with monkeypatch.context() as patch:
        patch.setattr(chain.ledger, "write", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            manage_release_images.main()
    assert case.paths[first].exists() and case.paths[last].read_bytes() == original
    for extra in ([], case.checks):
        with pytest.raises(ValueError, match="qualification"):
            case.call("promote", extra=extra)
    assert not case.pending.exists() and not case.formal.copies
    manage_release_images.main()
    job, listing = case.live[first]
    job["metadata"]["uid"] = "job-replacement"
    job["spec"]["selector"]["matchLabels"]["batch.kubernetes.io/controller-uid"] = "job-replacement"
    listing["items"][0]["metadata"]["ownerReferences"][0]["uid"] = "job-replacement"
    with pytest.raises(ValueError, match="replaced"):
        manage_release_images.main()
    proof = chain.ledger.read(case.paths[first])
    assert proof["jobUID"] == "job-" + first
    write(case.paths[first], dict(proof, jobUID="edited"))
    with pytest.raises(ValueError, match="qualification batch"):
        case.call("promote", extra=case.checks)
    assert not case.pending.exists() and not case.formal.copies


@pytest.mark.parametrize("changed", ["proof", "stage", "checks"])
def test_late_batch_change_stops_before_any_publication(reviewed, monkeypatch, changed):
    case = reviewed
    manage_release_images.main()
    role = next(iter(case.paths))
    stage = images._candidate_path(case.site, chain.ledger.read(case.receipts[role]))
    target = {"proof": case.paths[role], "stage": stage, "checks": case.output}[changed]
    monkeypatch.setattr(images, "verify_models", lambda *_: chain.write(target, {}))
    with pytest.raises(ValueError, match="qualification"):
        case.call("promote", extra=case.checks)
    assert not case.formal.copies and not case.pending.exists() and not case.actions


def test_standalone_confirmation_and_rollback_retain_original_batch(reviewed):
    case = reviewed
    manage_release_images.main()
    case.fail_readback = True
    with pytest.raises(ValueError, match="Interrupted"):
        case.call("promote", extra=case.checks)
    summary = chain.ledger.read(case.pending)["deliveryQualifications"]
    case.fail_readback = False
    case.call("confirm")
    accepted = chain.ledger.read(case.station.path)["current"]
    pin = chain.site_chart.rollback_target(case.station.repo, case.base, accepted, None)
    observed = dict(revision="r5")
    chain.site_chart.restored(case.station.repo, case.base, dict(accepted, revision="r5"), observed,
                              accepted, pin, executed=True)
    assert observed["deliveryQualifications"] == summary and summary["checksSha256"] == case.checks[2]
    assert case.actions.count("upgrade") == 1
