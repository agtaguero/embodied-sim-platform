"""Offline main event to a pinned site update. No Docker, cluster, private site or real Helm context."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.dev import plan_image_release as release, release_chart, release_site
from scripts.dev import site_delivery as delivery, site_release_plan as plans
from . import test_local_main_event as events, test_site_build_evidence as flow


batch, stage, site, update = flow.batch, flow.stage, flow.site, events.update
pin, write = flow.pin, flow.engine.write
EXAMPLE = "private-test-value"


@pytest.fixture
def station(site):
    base = site.path.parent
    settings = dict(stateDirectory=str(base), candidateDirectory=str(base / "candidates"),
                    namespace="workspace", release="single", qualificationNamespace="test-jobs",
                    helm=["helm"], kubectl=["kubectl"], timeout="8m",
                    qualificationCommands={role: {"command": ["/app/check"], "args": [role]}
                                           for role in (flow.DATA, flow.EXPORT)},
                    formal=dict(url="https://images.invalid", pull="images.invalid"),
                    candidate=dict(url="https://stage.invalid", pull="stage.invalid"))
    site.settings = base / "site.json"
    site.observed = base / "observed-r2.json"
    site.values = base / "values.json"
    site.state = flow.ledger.read(site.path)
    site.catalog = plans.catalog_at(site.repo, site.commit)
    profiles = [dict(id=k, image=release_site.pin("images.invalid", k, d)) for k, d in release_site.records(site.state).items()]
    values = dict(images={}, clusterConfiguration=dict(profiles=profiles), clusterConfigMap="workers", notes=EXAMPLE)
    values["releaseImageBindings"] = release_site.image_bindings(values)
    write(site.values, values)
    write(site.settings, settings)
    write(base / "legacy-bindings.json", {})
    write(site.observed, dict(revision="r2", legacyBindings={}, configMapUID="worker-config",
                              readyPods=dict(web=["p1"], api=["p2"], orchestrator=["p3"]),
                              imageBindingsDigest=release_site.bindings_digest("r2", release_site.image_overlay(values))))
    return site


def options(station):
    return dict(**station.options, site=pin(station.settings), accepted_values=pin(station.values),
                observed_sha256=pin(station.observed)[1], check_receipt=flow.image_promotion.check_receipt)


def assemble(station, revision="r3", **changes):
    return plans.assemble(station.repo, station.path, station.commit, revision, **{**options(station), **changes})


def cli(station):
    opts = options(station)
    args = ["--state", str(station.path), "--revision", "r3", "--commit", station.commit,
            "--observed-sha256", opts["observed_sha256"]]
    for key in ("site", "handoff", "batch", "accepted_values", "inputs", "limits"):
        args.extend(["--" + key.replace("_", "-"), *opts[key]])
    for row in opts["receipts"]:
        args.extend(["--role-receipt", *map(str, row)])
    for key, value in opts["bases"].items():
        args.extend(["--" + key.lower().replace("_", "-"), value])
    for extension in opts["extensions"]:
        args.extend(["--extend-catalog", *extension])
    return args


@pytest.mark.parametrize("check", [None, {}, {"command": []}, {"command": "/bin/true"},
                                   {"command": ["/app/check"], "args": [None]}])
def test_delivery_requires_a_declared_program_for_each_rebuilt_role(station, check):
    settings = flow.ledger.read(station.settings)
    settings["qualificationCommands"][flow.DATA] = check
    write(station.settings, settings)
    with pytest.raises(ValueError, match="qualification command"):
        assemble(station)


def test_claimed_main_requires_the_original_completion_and_suite(station, update, capsys):
    assert station is update
    built = events.invoke(update, capsys)
    event = events.invoke(update, capsys, *events.extend_unrelated(update))
    assert event["decision"] == "reuse" and event["main_completion"] == built["main_completion"]
    folder = Path(event["directory"])
    work = Path(event["work"])
    rows = [(role, work / "staged" / (role + ".json"), work / "built" / (role + ".json"), sealed, digest)
            for role, _, _, sealed, digest in station.options["receipts"]]
    station.options.update(handoff=pin(folder / "handoff.json"), batch=pin(work / "batch.json"), receipts=rows)
    arguments = cli(station)
    completion = event["main_completion"]
    release.main([*arguments, "--main-completion", *completion])
    raw = capsys.readouterr().out
    plan = json.loads(raw)
    proof = plan["rebuild"]["delivery"]["evidence"]
    assert proof["main_result_sha256"] == pin(folder / "result.json")[1] == completion[0]
    assert proof["regression_sha256"] == event["regression_sha256"] == completion[2]
    assert str(folder) not in raw and completion[1] not in raw
    assert assemble(station, main_completion=completion) == plan
    for field in ("main_result_sha256", "regression_sha256"):
        changed = deepcopy(plan)
        del changed["rebuild"]["delivery"]["evidence"][field]
        with pytest.raises(ValueError):
            plans.verify_binding(station.repo, station.state, changed)
    with pytest.raises(ValueError, match="main-completion"):
        assemble(station)
    with pytest.raises(ValueError):
        assemble(station, main_completion=["9" * 64, *completion[1:]])
    with pytest.raises(ValueError, match="regression"):
        assemble(station, main_completion=[*completion[:2], "a" * 64])
    manual = deepcopy(plan)
    for name in ("main_result_sha256", "regression_sha256"):
        del manual["rebuild"]["delivery"]["evidence"][name]
    with pytest.raises(ValueError, match="main-completion"):
        plans.check_source(station.repo, station.path, manual)
    suite = Path(completion[1]).with_name("pytest.xml")
    raw = suite.read_bytes()
    suite.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="Regression"):
        assemble(station, main_completion=completion)
    suite.write_bytes(raw)
    # Even a newly pinned output must have actually completed this batch.
    finished = flow.ledger.read(folder / "result.json")
    for field in ("batch_sha256", "staged_sha256", "handoff_sha256", "claim_sha256", "decision"):
        changed = dict(finished)
        changed[field] = "hold" if field == "decision" else "1" * 64
        _, different = write(folder / "result.json", changed)
        with pytest.raises(ValueError):
            assemble(station, main_completion=[different, *completion[1:]])
    (folder / "result.json").rename(folder / "interrupted")
    with pytest.raises(ValueError):
        plans.check_source(station.repo, station.path, plan)
    with pytest.raises(ValueError):
        assemble(station, main_completion=completion)


def test_pinned_event_roundtrip_during_uncommitted_workspace_changes(station, capsys):
    (station.repo / release_chart.CHART / "values.yaml").write_text("ignored")
    (station.repo / flow.single.updates.CATALOG).write_text("{}")
    old = {p: pin(p) for p in (station.settings, station.path, station.observed, station.values)}
    plan = assemble(station)
    release.main(cli(station))
    raw = capsys.readouterr().out
    assert json.loads(raw) == plan and EXAMPLE not in raw and str(station.path.parent) not in raw
    assert "images.invalid" not in raw and "worker-config" not in raw
    assert old == {p: pin(p) for p in old}
    assert not (station.path.parent / "pending.json").exists()
    saved = station.path.with_name("pinned.json")
    write(saved, plan)
    with pytest.raises(ValueError, match="pinned site plan"):
        flow.image_promotion.manual_plan(saved)
    assert release.verify_plan(station.repo, station.state, plan).keys() == {flow.DATA, flow.EXPORT}
    lock = plan["rebuild"]["delivery"]
    assert lock["chart_sha256"] == release_chart.identity(station.repo, station.commit, {})
    assert lock["evidence"]["receipts"].keys() == plan["images"].keys()
    assert lock["observed_sha256"] == pin(station.observed)[1]
    assert lock["accepted_values_sha256"] == pin(station.values)[1]
    assert lock["site_file_sha256"] == pin(station.settings)[1]
    for role, _, _, sealed, digest in station.options["receipts"]:
        assert lock["evidence"]["receipts"][role]["sealed_sha256"] == digest
        assert plan["images"][role] == flow.ledger.read(Path(sealed))["manifest_digest"]


@pytest.mark.parametrize("fault", [
    "revision", "uid", "readiness", "prior_revision", "path", "same_registry", "empty_target", "chart",
    "stale_slot", "absent_templates", "unexpected_plan", "omitted_pin", "tamper", "manual", "bad_binding",
])
def test_fail_closed_without_printing_site_values(station, fault, capsys):
    def alter(path, **fields):
        write(path, dict(flow.ledger.read(path), **fields))

    args = cli(station)
    if fault in {"uid", "readiness", "prior_revision", "path", "same_registry", "empty_target", "stale_slot", "chart",
                 "absent_templates", "bad_binding"}:
        if fault == "uid":
            alter(station.observed, configMapUID="")
        elif fault == "chart":
            alter(station.observed, appliedChart={"chart_sha256": "5" * 64})
        elif fault == "readiness":
            alter(station.observed, readyPods={"web": [1]})
        elif fault == "prior_revision":
            alter(station.observed, revision="r1")
        elif fault == "path":
            alter(station.settings, stateDirectory=str(station.repo))
        elif fault == "same_registry":
            alter(station.settings, candidate=flow.ledger.read(station.settings)["formal"])
        elif fault == "empty_target":
            alter(station.settings, helm=[])
        elif fault == "stale_slot":
            alter(station.values, releaseImageBindings={"unbound": EXAMPLE})
        elif fault == "absent_templates":
            alter(station.settings, releaseHelm=[dict(chart="/different")])
        else:
            alter(station.values, clusterConfiguration={"profiles": [{"id": EXAMPLE, "image": EXAMPLE}]})
        args = cli(station)
    elif fault == "revision":
        args[args.index("--revision") + 1] = "r4"
    elif fault == "unexpected_plan":
        args.extend(["--pair", "a", "b"])
    elif fault == "omitted_pin":
        i = args.index("--batch")
        del args[i:i + 3]
    elif fault == "tamper":
        alter(station.values, changed=EXAMPLE)
    else:
        args = ["--pair", "a", "b", "--state", str(station.path), "--commit", station.commit, "--revision", "r3",
                "--site", *pin(station.settings)]
    with pytest.raises(SystemExit) as result:
        release.main(args)
    assert result.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and EXAMPLE not in captured.err


def test_only_the_expected_main_may_advance_even_if_a_later_commit_is_not_a_build_change(station):
    plan = assemble(station)
    flow.materials.change(station.repo, "docs/later.md")
    with pytest.raises(ValueError, match="main"):
        release.verify_plan(station.repo, station.state, plan)
    with pytest.raises(ValueError, match="main"):
        plans.check_source(station.repo, station.path, plan)


@pytest.mark.parametrize("fault", ["pending", "broken", "extra", "marker", "raw", "main"])
def test_catch_mutations_after_all_receipts_and_inputs_have_been_checked(station, monkeypatch, fault):
    original = plans.derive

    def mutate(*args):
        result = original(*args)
        if fault == "main":
            flow.materials.change(station.repo, "docs/update.md")
        elif fault == "raw":
            station.path.write_bytes(station.path.read_bytes() + b" ")
        elif fault == "marker":
            delivery.pause(station.path.parent, "withdraw", "r3")
        elif fault == "extra":
            args[-1]["rebuild"]["builds"][flow.EXPORT]["unexpected"] = EXAMPLE
        else:
            path = station.path.with_name("pending.json")
            if fault == "pending":
                write(path, {})
            else:
                path.symlink_to("missing")
        return result

    monkeypatch.setattr(plans, "derive", mutate)
    with pytest.raises(ValueError):
        assemble(station)


def test_plan_shape_and_exact_pending_digest_for_retry(station):
    original = assemble(station)
    for change in [lambda v: v.update(schema="unknown"), lambda v: v["evidence"]["receipts"].pop(flow.DATA),
                   lambda v: v["evidence"].update(delivery_epoch="stale"), lambda v: v.update(observed_sha256=None),
                   lambda v: v["evidence"]["receipts"][flow.DATA].pop("local_sha256"),
                   lambda v: v["evidence"].update(release_revision="r0"), lambda v: v.update(site="ignored")]:
        plan = deepcopy(original)
        change(plan["rebuild"]["delivery"])
        with pytest.raises(ValueError):
            release.verify_plan(station.repo, station.state, plan)
    journal = station.path.with_name("pending.json")
    key = "8" * 64
    with pytest.raises(ValueError):
        plans.check_source(station.repo, station.path, original, pending=key)
    write(journal, dict(deliveryPlanSha256=key))
    assert plans.check_source(station.repo, station.path, original, pending=key) == station.state
    for forbidden in (None, "7" * 64):
        with pytest.raises(ValueError):
            plans.check_source(station.repo, station.path, original, pending=forbidden)
    journal.rename(journal.with_suffix(".other"))
    journal.symlink_to(journal.with_suffix(".other"))
    with pytest.raises(ValueError):
        plans.check_source(station.repo, station.path, original, pending=key)
