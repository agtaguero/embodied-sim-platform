"""One main event through real Git, offline staging and fake Docker, no live site."""

from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from scripts.dev import local_main_event as events, local_regression as gate
from . import test_site_build_evidence as cases, test_image_handoff as handoffs
from .test_plan_image_updates import commit


batch, stage, site = cases.batch, cases.stage, cases.site
original = subprocess.run


def regression(root, head, out):
    out.mkdir()
    (out / "pytest.log").write_text("3 passed, 1 skipped")
    (out / "pytest.xml").write_text(
        '<testsuites><testsuite tests="4" skipped="1" errors="0" failures="0">'
        '<testcase/><testcase/><testcase/><testcase><skipped/></testcase></testsuite></testsuites>')
    record = gate._evidence(out, head, gate._tree(root, head))
    return cases.engine.write(out / gate.RECEIPT, record)


@pytest.fixture
def update(site, monkeypatch, tmp_path):
    # Exercise the actual staging subprocess. All engine operations stay synthetic.
    site.tags.clear()
    delegated = subprocess.run
    site.calls = []

    def run(cmd, **kwargs):
        if cmd[0] == sys.executable and "--check-materials" in cmd:
            assert str(site.repo / "scripts/dev/build_capability_image.py") in cmd
            site.calls.append("stage")
            return original(cmd, **kwargs)
        if list(cmd[:3]) == ["docker", "buildx", "build"]:
            site.calls.append("build")
        return delegated(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(events.single.build, "ROOT", site.repo)
    site.scratch = tmp_path / "scratch"
    site.scratch.mkdir()
    site.peaks = cases.engine.write(tmp_path / "peaks", {cases.DATA: 10, cases.EXPORT: 10})
    checked = regression(site.repo, site.commit, tmp_path / "regression")
    site.cli = ["--expect-main", site.commit, "--state", str(site.path), "--regression", *checked,
                "--inputs", *site.options["inputs"], "--limits", *site.options["limits"], "--peaks", *site.peaks,
                "--extend-catalog", *site.options["extensions"][0],
                "--python-image", site.options["bases"]["PYTHON_IMAGE"],
                "--export-python-image", site.options["bases"]["EXPORT_PYTHON_IMAGE"],
                "--scratch-directory", str(site.scratch), "--scratch-free-bytes", "0"]
    site.anchor = tmp_path / "main-events"
    # The real staging child must inherit a valid descriptor from the simulated engine lock.
    with tempfile.TemporaryFile(dir=tmp_path) as fd:
        site.engine_fd = fd.fileno()
        monkeypatch.setattr(events.single, "engine_lock", lambda: nullcontext(site.engine_fd))
        yield site


def invoke(update, capsys, *extra, expected=0, preview=False):
    code = events.main([*update.cli, *extra, *([] if preview else ["--build"])])
    assert code == expected
    return json.loads(capsys.readouterr().out)


def test_staging_and_build_share_a_single_scratch_and_engine_reservation(update, capsys, monkeypatch):
    run = subprocess.run
    seen = []

    def checked(cmd, **kwargs):
        if cmd[0] == sys.executable and ("--check-materials" in cmd or "--expected-stage-sha256" in cmd):
            assert kwargs["pass_fds"] == (update.engine_fd,)
            with pytest.raises(BlockingIOError):
                with events.single.serial(update.scratch):
                    pytest.fail("Another build entered the workspace during staging")
            seen.append("stage" if "--check-materials" in cmd else "build")
        return run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", checked)
    assert invoke(update, capsys)["decision"] == "built"
    assert seen == update.calls == ["stage", "stage", "build", "build"]


def test_busy_engine_leaves_an_unclaimed_event_for_the_next_delivery(update, capsys):
    with events.single.serial(update.scratch):
        with pytest.raises(SystemExit):
            invoke(update, capsys)
    capsys.readouterr()
    assert not update.anchor.exists() and not update.calls
    assert invoke(update, capsys)["decision"] == "built"


@pytest.mark.parametrize("limit", ["max_tags", "max_ids", "max_role_builds", "max_logical_bytes"])
def test_full_project_stops_before_material_expansion(update, capsys, tmp_path, limit):
    tight = cases.engine.write(tmp_path / "exhausted", dict(cases.engine.LIMITS, **{limit: 0}))
    decision = invoke(update, capsys, "--limits", *tight, expected=1)
    assert limit in decision["blockers"] and not update.calls
    assert not list(update.scratch.iterdir()) and not update.tags


def test_shared_volume_reserves_expansion_on_top_of_new_configs(update, capsys, monkeypatch):
    original = events.single.inventory.snapshot
    monkeypatch.setattr(events.single.inventory, "snapshot",
                        lambda: dict(original(), docker_device=update.scratch.stat().st_dev))
    # 30 bytes would exactly cover 2 x 10 plus the Docker reserve, but the second checkout coexists.
    result = invoke(update, capsys, expected=1)
    assert "shared-reserve" in result["blockers"] and not update.calls and not update.tags


def test_each_staging_child_checks_the_role_peak_even_when_objects_are_small(update, capsys, monkeypatch):
    disk = events.single.staging.shutil
    original = disk.disk_usage

    def changed(path):
        if Path(path).name == "staged" and update.calls == ["stage"]:
            return original(path)._replace(free=9)
        return original(path)

    monkeypatch.setattr(disk, "disk_usage", changed)
    result = invoke(update, capsys, expected=1)
    assert result["blockers"] == ["material-check"] and update.calls == ["stage"]
    assert list(result["blocked"].values()) == [["staging-failed"]] and not update.tags


def test_verified_update_runs_real_staging_then_rechecks_all_tags_without_rebuilding(update, capsys):
    before = update.path.read_bytes()
    preview = invoke(update, capsys, preview=True)
    assert preview["decision"] == "build" and not update.anchor.exists()
    assert not update.calls and not update.tags
    built = invoke(update, capsys)
    assert built["decision"] == "built" and not built["duplicate"] and not built["deployed"]
    assert (built["passed"], built["skipped"]) == (3, 1)
    assert built["event_id"] == preview["event_id"]
    assert update.calls == ["stage", "stage", "build", "build"] and len(update.tags) == 2
    files = {p: p.read_bytes() for p in [*update.anchor.rglob("*"), *update.scratch.rglob("*")] if p.is_file()}
    same = invoke(update, capsys)
    assert same == dict(built, decision="reuse", duplicate=True)
    work = Path(built["work"])
    original = update.options["receipts"]
    rows = [(role, work / "staged" / (role + ".json"), work / "built" / (role + ".json"), sealed, digest)
            for role, _, _, sealed, digest in original]
    pairs, proof = cases.verify(update, handoff=(Path(built["directory"]) / "handoff.json", built["handoff_sha256"]),
                                batch=(work / "batch.json", built["batch_sha256"]), receipts=rows)
    assert proof["event_id"] == built["event_id"]
    plan = cases.release.assemble(update.repo, cases.ledger.read(update.path), update.commit, "r3", (), pairs,
                                  cases.image_promotion.check_receipt)
    assert sorted(plan["images"]) == built["rebuild"]
    assert files == {p: p.read_bytes() for p in [*update.anchor.rglob("*"), *update.scratch.rglob("*")] if p.is_file()}
    assert update.path.read_bytes() == before and not update.path.with_name("pending.json").exists()
    update.tags.pop(next(iter(update.tags)))
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    assert update.calls == ["stage", "stage", "build", "build"]


def changed(update, head, tmp_path):
    args = update.cli
    args[args.index("--expect-main") + 1] = head
    i = args.index("--regression") + 1
    args[i:i + 2] = regression(update.repo, head, tmp_path / ("regression-" + head))


def test_unchecked_tip_cannot_use_old_success_and_reverted_change_is_a_noop(update, capsys, tmp_path):
    git = events.single.build.git
    head = commit(update.repo, **{"docs/explain.md": "next"})
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    update.cli[1] = head
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    capsys.readouterr()
    git(update.repo, "rm", "--quiet", "local_platform/shared.py")
    changed(update, commit(update.repo), tmp_path)
    assert invoke(update, capsys)["decision"] == "noop"
    changed(update, commit(update.repo, **{handoffs.CHART: "replicas: 1\n"}), tmp_path)
    assert invoke(update, capsys, expected=1)["decision"] == "deployment-review"
    assert not update.calls and not update.anchor.exists()


def test_busy_duplicate_and_interrupted_attempt_never_restart_the_batch(update, capsys, monkeypatch):
    original_build = events._build
    observed = []

    def interrupt(*args):
        with events.site.writer(update.path.parent):
            pass  # No publication lock is held for the whole staging and build.
        observed.append(invoke(update, capsys, expected=1))
        raise OSError("lost build host")

    monkeypatch.setattr(events, "_build", interrupt)
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    capsys.readouterr()
    monkeypatch.setattr(events, "_build", original_build)
    duplicate = invoke(update, capsys, expected=1)
    assert observed == [duplicate]
    assert duplicate["duplicate"] and duplicate["blockers"] == ["in-progress-or-interrupted"]
    assert not update.calls


def test_held_batch_and_original_scratch_request_are_sticky_across_attempts(update, capsys, tmp_path):
    limited = cases.engine.write(tmp_path / "tight", dict(cases.engine.LIMITS, max_tags=1))
    first = invoke(update, capsys, "--limits", *limited, expected=1)
    assert "max_tags" in first["blockers"] and first["decision"] == "hold"
    assert invoke(update, capsys, "--limits", *limited, expected=1) == dict(first, duplicate=True)
    alternate = tmp_path / "other"
    alternate.mkdir()
    for args in [[], ["--limits", *limited, "--scratch-directory", str(alternate)]]:
        with pytest.raises(SystemExit):
            invoke(update, capsys, *args)
    assert not update.calls and not list(alternate.iterdir()) and not update.tags


def test_staging_failure_does_not_start_engine_or_turn_into_a_later_success(update, capsys):
    inputs = Path(update.options["inputs"][0])
    blob, = (inputs.parents[2] / "blobs").rglob(cases.sha256(b"wheel").hexdigest())
    original_bytes = blob.read_bytes()
    blob.write_bytes(b"x" * len(original_bytes))
    held = invoke(update, capsys, expected=1)
    assert held["decision"] == "hold" and held["blockers"] == ["material-check"]
    blob.write_bytes(original_bytes)
    assert invoke(update, capsys, expected=1) == dict(held, duplicate=True)
    assert not update.tags


@pytest.mark.parametrize("move", ["main", "pause", "pending", "ledger", "regression"])
def test_changed_authority_at_completion_never_finalizes_the_event(update, capsys, monkeypatch, move):
    run = events.batch.run_locked

    def race(*args):
        result = run(*args)
        assert result["decision"] == "built"
        if move == "main":
            commit(update.repo, **{"next": "newer"})
        elif move == "pause":
            with events.site.writer(update.path.parent):
                events.site.pause(update.path.parent, "rollback", "r2")
        elif move == "pending":
            update.path.with_name("pending.json").write_text("{}")
        elif move == "ledger":
            update.path.write_bytes(update.path.read_bytes() + b" ")
        else:
            (update.path.parent / "regression/pytest.log").write_text("different")
        return result

    monkeypatch.setattr(events.batch, "run_locked", race)
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    assert update.calls.count("build") == 2
    assert not list(update.anchor.rglob("result.json"))
    assert len(list(update.scratch.rglob(".batch-progress-*"))) == 2


def test_rollback_requires_explicit_resume_then_rechecks_new_epoch_and_reused_images(update, capsys):
    first = invoke(update, capsys)
    path = update.path.parent
    gatekeeper = events.site
    with gatekeeper.writer(path):
        gatekeeper.pause(path, "rollback", "r2")
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    capsys.readouterr()
    catalog = cases.ledger.read(update.repo / events.single.updates.CATALOG)
    with gatekeeper.writer(path):
        gatekeeper.resume(update.repo, path, catalog, commit=update.commit, revision="r2",
                          state_hash=cases.pin(update.path)[1], paused_hash=cases.pin(path / gatekeeper.MARKER)[1])
    reused = []
    for role in first["rebuild"]:
        reused.extend(["--existing", *cases.pin(Path(first["work"]) / "built" / (role + ".json"))])
    second = invoke(update, capsys, *reused)
    assert second["decision"] == "reuse" and not second["duplicate"]
    assert second["event_id"] != first["event_id"] and update.calls.count("build") == 2
    assert invoke(update, capsys, *reused) == dict(second, duplicate=True)


@pytest.mark.parametrize("what", ["checkpoint", "report", "phase", "claim", "stage", "local", "handoff"])
def test_stale_or_swapped_evidence_cannot_authorize_a_replay(update, capsys, what):
    first = invoke(update, capsys)
    folder = Path(first["directory"])
    work = Path(first["work"])
    files = {"checkpoint": folder / "result.json", "report": work / "batch.json",
             "phase": folder / "staged.json", "claim": folder / "request.json",
             "stage": work / "staged" / (cases.DATA + ".json"), "local": work / "built" / (cases.EXPORT + ".json"),
             "handoff": folder / "handoff.json"}
    target = files[what]
    target.write_text("{}")
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    assert update.calls.count("build") == 2


@pytest.mark.parametrize("what", ["missing", "zero", "negative", "bool", "scratch", "sealed", "alias", "limits"])
def test_local_inputs_locked_before_claiming_any_build(update, capsys, tmp_path, what):
    if what == "scratch":
        extra = ["--scratch-free-bytes", "-1"]
    elif what == "sealed":
        extra = ["--scratch-directory", str(Path(update.options["inputs"][0]).parents[2] / "blobs")]
    elif what == "limits":
        extra = ["--limits", *cases.engine.write(tmp_path / "bad", dict(cases.engine.LIMITS, max_tags=False))]
    elif what == "alias":
        update.anchor.symlink_to(update.scratch, target_is_directory=True)
        extra = []
    else:
        peaks = {cases.DATA: 10}
        if what != "missing":
            peaks[cases.EXPORT] = {"zero": 0, "negative": -1, "bool": True}[what]
        extra = ["--peaks", *cases.engine.write(tmp_path / "bad", peaks)]
    with pytest.raises(SystemExit):
        invoke(update, capsys, *extra)
    assert not any(update.scratch.iterdir()) and not update.calls
    assert not update.anchor.exists() or update.anchor.is_symlink()


@pytest.mark.parametrize("key,value", [("deployed", True), ("regression_sha256", "0" * 64), ("decision", "unknown")])
def test_record_cannot_substitute_an_unverified_summary_on_duplicate(update, capsys, key, value):
    first = invoke(update, capsys)
    result = Path(first["directory"]) / "result.json"
    cases.engine.write(result, {**json.loads(result.read_bytes()), key: value})
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    assert update.calls.count("build") == 2


def test_changed_peak_policy_must_not_be_reported_as_complete(update, monkeypatch, capsys):
    build = events._build

    def changed_budget(*args):
        result = build(*args)
        Path(update.peaks[0]).write_bytes(b"{}")
        return result

    monkeypatch.setattr(events, "_build", changed_budget)
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    assert not list(update.anchor.rglob("result.json"))
