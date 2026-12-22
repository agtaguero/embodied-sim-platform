"""One main event through real Git, offline staging and fake Docker, no live site."""

from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from scripts.dev import local_main_event as events, local_regression as gate
from . import test_cache_only_build as cache_cases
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


@pytest.fixture
def main_cache(update, monkeypatch, tmp_path):
    commands, failures, _ = cache_cases.simulate_cache(monkeypatch, tmp_path, engine_fd=update.engine_fd)
    full = cases.engine.write(tmp_path / "no-room", dict(cases.engine.LIMITS, max_tags=0, max_ids=0,
                                                        max_logical_bytes=0, max_role_builds=0))
    update.cli += ["--limits", *full]
    return commands, failures


def test_full_image_budget_still_allows_an_isolated_main_cache_check(update, main_cache, capsys):
    commands, _ = main_cache
    ledger = update.path.read_bytes()
    for count in (1, 2):
        result = invoke(update, capsys, "--cache-only", "40", preview=True)
        assert "main_completion" not in result
        assert result["schema"] == "sim-platform-main-cache-check.v1"
        assert result["decision"] == "cache-only" and not result["deployed"]
        assert not result["claimed"] and "batch_sha256" not in result
        batch = result["cache_batch"]
        assert batch["event_id"] == result["event_id"] and result["cache_limit_bytes"] == 40
        assert batch["decision"] == "cache-only" and batch["checked"] == result["rebuild"]
        assert batch["additional_tags"] == 0 and not batch["built"]
        assert len(commands) == 2 * count and update.calls == ["stage"] * (count * 2)
        assert update.path.read_bytes() == ledger and not update.anchor.exists() and not update.tags
        assert not list(update.scratch.iterdir())
    held = invoke(update, capsys, expected=1)
    assert "max_tags" in held["blockers"] and not held["duplicate"] and len(commands) == 4


@pytest.mark.parametrize("fault,reason", [
    ("limit", "cache-limit"), ("staging", "engine-images-changed"), ("failure", "cache-build-failed"),
])
def test_main_cache_refuses_unreserved_or_incomplete_work(update, main_cache, monkeypatch, capsys, fault, reason):
    commands, failures = main_cache
    if fault == "staging":
        monkeypatch.setattr(events.single.inventory, "cache_snapshot",
                            lambda _: cache_cases.sample(image_rows=7 if update.calls else 6))
    if fault == "failure":
        failures.append("interrupted")
    result = invoke(update, capsys, "--cache-only", "39" if fault == "limit" else "40", preview=True, expected=1)
    assert result["decision"] == "hold" and reason in result["blockers"]
    assert len(commands) == int(fault == "failure") and len(update.calls) == (0 if fault == "limit" else 2)
    assert not update.anchor.exists() and not update.tags and not list(update.scratch.iterdir())


@pytest.mark.parametrize("extra", [
    ["--build"], ["--existing", "unused", "0" * 64], ["--cache-only", "0"], ["--cache-only", "-2"],
])
def test_main_cache_cannot_mix_receipts_or_disable_limits(update, main_cache, capsys, extra):
    with pytest.raises(SystemExit) as error:
        invoke(update, capsys, "--cache-only", "40", *extra, preview=True)
    assert error.value.code == 2 and not main_cache[0] and not update.calls and not update.anchor.exists()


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
    assert invoke(update, capsys, "--limits", *tight, expected=1) == dict(decision, duplicate=True)
    assert not list(update.scratch.iterdir()) and not update.tags


@pytest.mark.parametrize("limit,maximum", [
    ("max_tags", 2), ("max_ids", 2), ("max_role_builds", 1), ("max_logical_bytes", 20),
])
def test_occupied_image_budget_can_recover_before_claim(update, capsys, tmp_path, limit, maximum):
    engine = cases.engine
    limits = engine.write(tmp_path / "tight", dict(engine.LIMITS, **{limit: maximum}))
    old = engine.name().replace(engine.COMMIT[:12], update.commit[:12])
    update.tags[old] = engine.OTHER
    held = invoke(update, capsys, "--limits", *limits, expected=1)
    assert held["decision"] == "hold" and held["blockers"] == [limit] and not held["claimed"]
    assert invoke(update, capsys, "--limits", *limits, expected=1) == held
    assert not update.calls and not update.anchor.exists() and not list(update.scratch.iterdir())
    assert update.tags == {old: engine.OTHER}

    del update.tags[old]  # An independent retirement freed a slot under the same budget.
    built = invoke(update, capsys, "--limits", *limits)
    assert built["event_id"] == held["event_id"] and built["decision"] == "built"
    assert invoke(update, capsys, "--limits", *limits) == dict(built, decision="reuse", duplicate=True)
    assert update.calls == ["stage", "stage", "build", "build"] and len(update.tags) == 2


def test_missing_reuse_image_cannot_be_counted_as_releasable_capacity(update, capsys, tmp_path):
    engine = cases.engine
    limits = engine.write(tmp_path / "tight", dict(engine.LIMITS, max_tags=1))
    _, _, missing, *_ = update.options["receipts"][0]
    update.tags[engine.name()] = engine.OTHER
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--limits", *limits, "--existing", *cases.pin(missing))
    assert "missing from the local build inventory" in capsys.readouterr().err
    assert not update.calls and not update.anchor.exists() and not list(update.scratch.iterdir())


@pytest.mark.parametrize("reason,shortage", [("scratch-reserve", 9), ("shared-reserve", 30), ("reserve_bytes", 29)])
def test_initial_space_hold_allows_one_build_after_recovery(update, capsys, monkeypatch, reason, shortage):
    inventory = events.single.inventory
    free = shortage
    # On a shared volume 30 bytes cover two configs and the reserve, but not the concurrent checkout.
    if reason == "scratch-reserve":
        usage = inventory.shutil.disk_usage
        monkeypatch.setattr(inventory.shutil, "disk_usage",
                            lambda path: usage(path)._replace(free=free) if path == update.scratch else usage(path))
    else:
        snapshot = inventory.snapshot
        device = update.scratch.stat().st_dev if reason == "shared-reserve" else None
        monkeypatch.setattr(inventory, "snapshot", lambda: dict(snapshot(), docker_device=device, docker_free_bytes=free))
    held = invoke(update, capsys, expected=1)
    assert held["decision"] == "hold" and held["blockers"] == [reason] and not held["duplicate"]
    assert not held["claimed"] and "claim_sha256" not in held and "main_completion" not in held
    assert not update.anchor.exists() and not list(update.scratch.iterdir()) and not update.calls and not update.tags
    free = 40
    built = invoke(update, capsys)
    assert built["decision"] == "built" and built["event_id"] == held["event_id"] and not built["duplicate"]
    free = shortage
    assert invoke(update, capsys) == dict(built, decision="reuse", duplicate=True)
    assert update.calls == ["stage", "stage", "build", "build"] and len(update.tags) == 2


@pytest.mark.parametrize("shared", [False, True])
def test_material_floor_precedes_claim_even_if_declared_peaks_fit(update, capsys, monkeypatch, tmp_path, shared):
    # Each role stages the same five-byte wheel. The smaller declared checkout
    # and even both new outputs together would fit in the four available bytes.
    peaks = cases.engine.write(tmp_path / "small-peaks", {cases.DATA: 1, cases.EXPORT: 1})
    inventory = events.single.inventory
    with monkeypatch.context() as patch:
        if shared:
            snapshot = inventory.snapshot
            patch.setattr(inventory, "snapshot", lambda: dict(
                snapshot(), docker_device=update.scratch.stat().st_dev, docker_free_bytes=14))
        else:
            usage = inventory.shutil.disk_usage
            patch.setattr(inventory.shutil, "disk_usage",
                          lambda path: usage(path)._replace(free=4) if Path(path).is_relative_to(update.scratch)
                          else usage(path))
        held = invoke(update, capsys, "--peaks", *peaks, expected=1)
    assert held["blockers"] == ["shared-reserve" if shared else "scratch-reserve"]
    assert not held["claimed"] and "claim_sha256" not in held
    assert not update.anchor.exists() and not list(update.scratch.iterdir()) and not update.calls and not update.tags
    # Recover capacity and supply corrected peak budgets without a new event.
    built = invoke(update, capsys)
    assert built["event_id"] == held["event_id"] and built["decision"] == "built" and not built["duplicate"]
    assert update.calls == ["stage", "stage", "build", "build"]


def test_concurrent_claim_takes_precedence_over_a_space_hold(update, capsys, monkeypatch):
    preview = invoke(update, capsys, preview=True)
    directory = update.anchor / preview["event_id"]
    snapshot = events.single.inventory.snapshot

    def race():
        with pytest.raises(BlockingIOError):
            with events.single.serial(update.scratch):
                pytest.fail("Capacity checked outside the build reservation")
        with events.site.writer(update.path.parent):
            directory.mkdir(parents=True)
        return dict(snapshot(), docker_free_bytes=0)

    monkeypatch.setattr(events.single.inventory, "snapshot", race)
    result = invoke(update, capsys, expected=1)
    assert result["duplicate"] and result["blockers"] == ["in-progress-or-interrupted"]
    assert not list(directory.iterdir()) and not list(update.scratch.iterdir()) and not update.calls


def test_space_recovery_does_not_clear_a_policy_hold(update, capsys, monkeypatch, tmp_path):
    limited = cases.engine.write(tmp_path / "tight", dict(cases.engine.LIMITS, max_tags=1))
    snapshot = events.single.inventory.snapshot
    with monkeypatch.context() as patch:
        patch.setattr(events.single.inventory, "snapshot", lambda: dict(snapshot(), docker_free_bytes=0))
        held = invoke(update, capsys, "--limits", *limited, expected=1)
    assert held["blockers"] == ["max_tags", "reserve_bytes"]
    assert invoke(update, capsys, "--limits", *limited, expected=1) == dict(held, duplicate=True)
    assert not update.calls and not update.tags


def test_space_hold_after_staging_preserves_the_original_batch(update, capsys, monkeypatch):
    snapshot = events.single.inventory.snapshot
    device = update.scratch.stat().st_dev
    with monkeypatch.context() as patch:
        patch.setattr(events.single.inventory, "snapshot",
                      lambda: dict(snapshot(), docker_device=device, docker_free_bytes=30 if update.calls else 40))
        held = invoke(update, capsys, expected=1)
    assert held["blockers"] == ["shared-reserve"] and "batch_sha256" in held
    assert invoke(update, capsys, expected=1) == dict(held, duplicate=True)
    assert update.calls == ["stage", "stage"] and not update.tags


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
    monkeypatch.setattr(disk, "disk_usage", original)
    assert invoke(update, capsys, expected=1) == dict(result, duplicate=True)
    assert update.calls == ["stage"]


def test_verified_update_runs_real_staging_then_rechecks_all_tags_without_rebuilding(update, capsys):
    before = update.path.read_bytes()
    preview = invoke(update, capsys, preview=True)
    assert preview["decision"] == "build" and not update.anchor.exists()
    assert "main_completion" not in preview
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
                                batch=(work / "batch.json", built["batch_sha256"]), receipts=rows,
                                main_completion=built["main_completion"])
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


def extend_unrelated(update):
    path, _ = update.options["extensions"][-1]
    data = json.loads(Path(path).read_bytes())
    sha = "b" * 64
    item = dict(kind="wheel", filename="unused-1.0-py3-none-any.whl", state="cached",
                blob_sha256=sha, expected_sha256=sha)
    extra, pin = cases.materials.extend(Path(path), "unrelated", items=dict(data["items"], unused=item),
                                        objects={**data["objects"], sha: {"bytes": 123}})
    return "--extend-catalog", str(extra), pin


def test_unrelated_catalog_batch_replays_the_original_pins_without_creating_tags(update, capsys):
    built = invoke(update, capsys)
    extension = extend_unrelated(update)
    preview = invoke(update, capsys, *extension, preview=True)
    assert preview["event_id"] != built["event_id"]
    files = {p: p.read_bytes() for p in [*update.anchor.rglob("*"), *update.scratch.rglob("*")] if p.is_file()}
    tags = dict(update.tags)
    repeated = invoke(update, capsys, *extension)
    assert repeated["decision"] == "reuse" and repeated["duplicate"]
    assert repeated["requested_event_id"] == preview["event_id"]
    assert repeated["event_id"] == built["event_id"]
    handoff = json.loads((Path(built["directory"]) / "handoff.json").read_bytes())
    assert repeated["selected_catalog_chain"] == handoff["catalog_chain"]
    assert files == {p: p.read_bytes() for p in [*update.anchor.rglob("*"), *update.scratch.rglob("*")] if p.is_file()}
    assert update.calls == ["stage", "stage", "build", "build"] and update.tags == tags
    update.tags.pop(next(iter(update.tags)))
    with pytest.raises(SystemExit):
        invoke(update, capsys, *extension)
    assert update.calls == ["stage", "stage", "build", "build"]


def test_interrupted_base_claim_is_not_bypassed_by_later_catalogs(update, capsys, monkeypatch):
    unrelated = extend_unrelated(update)
    index = update.cli.index("--extend-catalog")
    first = update.cli[index:index + 3]
    del update.cli[index:index + 3]
    pending = []

    def interrupt(*args):
        pending.append(invoke(update, capsys, *first, *unrelated, expected=1))
        raise OSError("interrupted")

    monkeypatch.setattr(events, "_build", interrupt)
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    capsys.readouterr()
    again = invoke(update, capsys, *first, *unrelated, expected=1)
    assert pending == [again]
    assert again["blockers"] == ["in-progress-or-interrupted"] and again["duplicate"]
    assert len(again["selected_catalog_chain"]) == 1
    assert len(list(update.anchor.iterdir())) == 1
    assert not update.calls and not update.tags


def test_matching_new_wheel_name_requires_the_new_catalog_even_for_an_existing_digest(update, capsys, tmp_path):
    built = invoke(update, capsys)
    path = Path(update.options["extensions"][0][0])
    items = json.loads(path.read_bytes())["items"]
    items["extra"] = dict(items["one"], filename="foo-1-1-py3-none-any.whl")
    extra, pin = cases.materials.extend(path, "extra", items=items)
    limited = cases.engine.write(tmp_path / "tight", dict(cases.engine.LIMITS, max_tags=1))
    fresh = invoke(update, capsys, "--extend-catalog", str(extra), pin, "--limits", *limited, expected=1)
    assert fresh["event_id"] != built["event_id"] and not fresh["duplicate"]
    assert fresh["decision"] == "hold" and "max_tags" in fresh["blockers"]
    assert update.calls == ["stage", "stage", "build", "build"]


def test_unrelated_batch_cannot_hide_changed_policy_or_substituted_input(update, capsys, tmp_path, monkeypatch):
    invoke(update, capsys)
    extension = extend_unrelated(update)
    alternate = cases.engine.write(tmp_path / "other-peaks", {cases.DATA: 9, cases.EXPORT: 11})
    with pytest.raises(SystemExit):
        invoke(update, capsys, *extension, "--peaks", *alternate)
    assert "local build request" in capsys.readouterr().err
    replay = events._repeat

    def swap(*args):
        result = replay(*args)
        Path(extension[1]).write_bytes(b"{}")
        return result

    monkeypatch.setattr(events, "_repeat", swap)
    with pytest.raises(SystemExit):
        invoke(update, capsys, *extension)
    assert "catalog digest mismatch" in capsys.readouterr().err
    assert len(list(update.anchor.iterdir())) == 1 and len(update.tags) == 2
    assert update.calls == ["stage", "stage", "build", "build"]


def test_predecessor_arriving_during_claim_blocks_new_staging(update, capsys, monkeypatch):
    preview = invoke(update, capsys, preview=True)
    extension = extend_unrelated(update)
    claim = events._claim

    def concurrent(*args):
        (update.anchor / preview["event_id"]).mkdir(parents=True)
        return claim(*args)

    monkeypatch.setattr(events, "_claim", concurrent)
    with pytest.raises(SystemExit):
        invoke(update, capsys, *extension)
    assert "claimed a catalog prefix" in capsys.readouterr().err
    assert len(list(update.anchor.iterdir())) == 1 and not list(update.scratch.iterdir())
    assert not update.calls and not update.tags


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
    assert invoke(update, capsys, "--cache-only", "40", preview=True)["decision"] == "noop"
    changed(update, commit(update.repo, **{handoffs.CHART: "replicas: 1\n"}), tmp_path)
    assert invoke(update, capsys, expected=1)["decision"] == "deployment-review"
    assert invoke(update, capsys, "--cache-only", "40", preview=True, expected=1)["decision"] == "deployment-review"
    assert not update.calls and not update.anchor.exists()


def last_progress(errors):
    last = [json.loads(line) for line in errors.splitlines() if line.startswith('{"batch_progress"')][-1]
    return last["batch_progress"], last["sha256"]


def interrupt_after_checkpoint(monkeypatch, capsys, command, count=1):
    progress = events.batch.build_batch_progress.Progress
    record = progress.record

    def interrupt(self, path, result):
        record(self, path, result)
        if len(self.receipts) == count:
            raise OSError("lost build host after checkpoint")

    with monkeypatch.context() as patch:
        patch.setattr(progress, "record", interrupt)
        with pytest.raises(SystemExit):
            command()
    errors = capsys.readouterr().err
    assert "lost build host after checkpoint" in errors
    return last_progress(errors)


def test_explicit_resume_finishes_the_claim_without_rebuilding_the_prefix(update, capsys, monkeypatch):
    checkpoint = interrupt_after_checkpoint(monkeypatch, capsys, lambda: invoke(update, capsys))
    waiting = invoke(update, capsys, expected=1)
    assert waiting["blockers"] == ["in-progress-or-interrupted"]
    assert update.calls == ["stage", "stage", "build"]
    directory = Path(waiting["directory"])
    original = {path: cases.pin(path) for path in directory.iterdir()}
    resumed = invoke(update, capsys, "--resume", *checkpoint)
    assert resumed["decision"] == "built" and resumed["event_id"] == waiting["event_id"]
    assert resumed["main_completion"][0] == cases.pin(directory / "result.json")[1]
    assert {path: cases.pin(path) for path in original} == original
    report = json.loads((Path(resumed["work"]) / "batch.json").read_bytes())
    assert report["built"] == [cases.EXPORT] and report["roles"][cases.DATA]["decision"] == "reuse"
    repeated = invoke(update, capsys)
    assert repeated["decision"] == "reuse" and repeated["main_completion"] == resumed["main_completion"]
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--resume", *checkpoint)
    assert update.calls == ["stage", "stage", "build", "build"]


def test_resume_after_a_second_interruption_requires_the_latest_progress(update, capsys, monkeypatch):
    first = interrupt_after_checkpoint(monkeypatch, capsys, lambda: invoke(update, capsys))
    second = interrupt_after_checkpoint(monkeypatch, capsys, lambda: invoke(update, capsys, "--resume", *first), 2)
    assert Path(second[0]).parent != Path(first[0]).parent
    # A copied suffix has valid bytes and the right request, but its directory
    # was never registered as a continuation of the first checkpoint.
    forged = copy_progress(Path(second[0]))
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--resume", *forged)
    capsys.readouterr()
    tags = dict(update.tags)
    # A stale notification must not consume the event or rebuild the second
    # role even if its tag disappeared while the runner was down.
    update.tags.pop(next(tag for tag in tags if cases.EXPORT in tag))
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--resume", *first)
    assert "unaccounted continuation" in capsys.readouterr().err
    update.tags.update(tags)
    stale = invoke(update, capsys, "--resume", *first, expected=1)
    assert stale["decision"] == "hold" and "main_completion" not in stale
    last = invoke(update, capsys, "--resume", *second)
    assert last["decision"] == "reuse" and last["main_completion"]
    assert invoke(update, capsys)["main_completion"] == last["main_completion"]
    assert update.calls == ["stage", "stage", "build", "build"]


def test_interrupted_receipt_collection_can_finish_without_replacing_any_output(update, capsys, monkeypatch):
    first = interrupt_after_checkpoint(monkeypatch, capsys, lambda: invoke(update, capsys))
    link = events.os.link

    def interrupt(source, target, **kwargs):
        if Path(target).parent.name == "resumed" and Path(target).stem == cases.EXPORT:
            raise OSError("lost host while collecting receipts")
        return link(source, target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(events.os, "link", interrupt)
        with pytest.raises(SystemExit):
            invoke(update, capsys, "--resume", *first)
    assert "lost host while collecting receipts" in capsys.readouterr().err
    work = Path(first[0]).parents[1]
    latest, = work.glob("resume-*/.batch-progress-0002")
    saved, = (work / "resumed").iterdir()
    assert saved.samefile(work / "built" / (cases.DATA + ".json"))
    conflict = saved.with_name(cases.EXPORT + ".json")
    conflict.write_bytes((latest.parent / conflict.name).read_bytes())
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--resume", *cases.pin(latest))
    assert "Unexpected prior main receipt" in capsys.readouterr().err
    assert not conflict.samefile(latest.parent / conflict.name)
    conflict.unlink()
    resumed = invoke(update, capsys, "--resume", *cases.pin(latest))
    assert resumed["decision"] == "reuse" and resumed["main_completion"]
    assert saved.samefile(work / "built" / saved.name) and update.calls == ["stage", "stage", "build", "build"]


def copy_progress(previous):
    clone = previous.parent.parent / "resume-copy"
    clone.mkdir()
    data = json.loads(previous.read_bytes())
    receipt = Path(data["receipts"][-1]["path"])
    (clone / receipt.name).write_bytes(receipt.read_bytes())
    data["receipts"][-1]["path"] = str(clone / receipt.name)
    return cases.engine.write(clone / previous.name, data)


@pytest.mark.parametrize("fault", ["commit", "catalog", "policy", "regression", "other-directory",
                                   "pin", "stage", "claim", "tag", "cache", "preview"])
def test_resume_cannot_replace_the_original_selection_or_evidence(update, capsys, monkeypatch, tmp_path, fault):
    progress, pin = interrupt_after_checkpoint(monkeypatch, capsys, lambda: invoke(update, capsys))
    directory, = update.anchor.iterdir()
    extra = []
    if fault == "commit":
        changed(update, commit(update.repo, **{"docs/new.md": "next"}), tmp_path)
    elif fault == "catalog":
        extra = extend_unrelated(update)
    elif fault == "policy":
        extra = ["--scratch-free-bytes", "1"]
    elif fault == "regression":
        (tmp_path / "regression/pytest.log").write_text("new run")
        extra = ["--regression", *cases.engine.write(tmp_path / "regression" / gate.RECEIPT,
                 gate._evidence(tmp_path / "regression", update.commit, gate._tree(update.repo, update.commit)))]
    elif fault == "other-directory":
        progress, pin = copy_progress(Path(progress))
    elif fault == "pin":
        pin = "0" * 64
    elif fault == "stage":
        (directory / "staged.json").write_text("{}")
    elif fault == "claim":
        (directory / "request.json").write_text("{}")
    elif fault == "tag":
        update.tags.clear()
    elif fault == "cache":
        extra = ["--cache-only", "40"]
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--resume", progress, pin, *extra, preview=fault in {"cache", "preview"})
    assert list(update.anchor.iterdir()) == [directory]
    assert not (directory / "result.json").exists() and not (directory / "verified-batch.json").exists()
    assert update.calls == ["stage", "stage", "build"]


@pytest.mark.parametrize("name", ["batch.json", "verified-batch.json"])
def test_receipt_sync_failure_never_strands_a_partial_report(update, capsys, monkeypatch, name):
    write = events._write
    outputs = []

    def interrupt(path, value):
        if path.name != name:
            return write(path, value)
        outputs.append(path)

        def fail(fd):
            events.os.ftruncate(fd, 7)
            raise OSError("interrupted receipt sync")

        with monkeypatch.context() as patch:
            patch.setattr(events.os, "fsync", fail)
            return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(events, "_write", interrupt)
        with pytest.raises(SystemExit):
            invoke(update, capsys)
    errors = capsys.readouterr().err
    assert "interrupted receipt sync" in errors
    assert len(outputs) == 1 and not outputs[0].exists()
    result = invoke(update, capsys, "--resume", *last_progress(errors))
    assert result["decision"] == "reuse" and result["main_completion"]
    assert update.calls == ["stage", "stage", "build", "build"]


def test_event_receipt_is_exclusive_even_for_identical_data(tmp_path):
    path = tmp_path / "batch.json"
    data = {"x": 1}
    events._write(path, data)
    with pytest.raises(FileExistsError):
        events._write(path, data)
    assert json.loads(path.read_bytes()) == data and list(tmp_path.iterdir()) == [path]


def interrupt_before_verification(update, capsys, monkeypatch, *, continuation=False):
    extra = []
    if continuation:
        first = interrupt_after_checkpoint(monkeypatch, capsys, lambda: invoke(update, capsys))
        extra = ["--resume", *first]
    write = events._write

    def interrupt(path, value):
        if path.name == "verified-batch.json":
            raise OSError("lost host before recording verified batch")
        return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(events, "_write", interrupt)
        with pytest.raises(SystemExit):
            invoke(update, capsys, *extra)
    errors = capsys.readouterr().err
    assert "lost host before recording verified batch" in errors
    waiting = invoke(update, capsys, expected=1)
    assert waiting["blockers"] == ["in-progress-or-interrupted"]
    return Path(waiting["directory"]), Path(waiting["work"]), last_progress(errors)


@pytest.mark.parametrize("continuation", [False, True])
def test_resume_unacknowledged_batch_preserves_the_original_report(update, capsys, monkeypatch, continuation):
    directory, work, progress = interrupt_before_verification(update, capsys, monkeypatch, continuation=continuation)
    original = {p: (p.stat().st_ino, cases.pin(p)[1]) for p in work.rglob("*") if p.is_file()}
    run = events.batch.run_locked

    def readonly(root, options, engine_fd):
        assert options.build_directory is None
        return run(root, options, engine_fd)

    monkeypatch.setattr(events.batch, "run_locked", readonly)
    result = invoke(update, capsys, "--resume", *progress)
    assert result["decision"] == "reuse"
    assert result["batch_sha256"] == original[work / "batch.json"][1]
    assert result["main_completion"][0] == cases.pin(directory / "result.json")[1]
    assert json.loads((directory / "result.json").read_bytes())["decision"] == "built"
    assert invoke(update, capsys)["main_completion"] == result["main_completion"]
    assert original == {p: (p.stat().st_ino, cases.pin(p)[1]) for p in work.rglob("*") if p.is_file()}
    assert update.calls == ["stage", "stage", "build", "build"]


@pytest.mark.parametrize("fault", ["tag", "prefix", "report-id", "claim", "held", "missing", "copy", "commit"])
def test_unacknowledged_report_alone_never_allows_completion_or_rebuild(
        update, capsys, monkeypatch, fault):
    directory, work, progress = interrupt_before_verification(update, capsys, monkeypatch, continuation=True)
    saved = work / "batch.json"
    local = work / "resumed" / (cases.DATA + ".json")
    if fault == "tag":
        update.tags.pop(next(iter(update.tags)))
    elif fault == "prefix":
        progress = cases.pin(work / "built/.batch-progress-0001")
    elif fault == "report-id":
        report = json.loads(saved.read_bytes())
        report["roles"][cases.DATA]["local_id"] = "sha256:" + "a" * 64
        saved.write_bytes(events._encode(report))
    elif fault == "claim":
        (directory / "request.json").write_text("{}")
    elif fault == "held":
        saved.write_bytes(events._encode(dict(decision="hold", blockers=["role-held"])))
    elif fault == "missing":
        (work / "built" / local.name).unlink()
    elif fault == "copy":
        local.unlink()
        local.write_bytes((work / "built" / local.name).read_bytes())
    elif fault == "commit":
        commit(update.repo, **{"docs/change.md": "next"})
    before = cases.pin(saved)
    with pytest.raises(SystemExit):
        invoke(update, capsys, "--resume", *progress)
    assert not (directory / "result.json").exists() and not (directory / "verified-batch.json").exists()
    assert cases.pin(saved) == before and update.calls == ["stage", "stage", "build", "build"]


def _finish_with_busy_site(update, capsys, monkeypatch):
    build = events._build
    with ExitStack() as locks, monkeypatch.context() as patch:
        def busy(*args):
            done = build(*args)
            assert done["decision"] == "built"
            locks.enter_context(events.site.writer(update.path.parent))
            return done

        patch.setattr(events, "_build", busy)
        with pytest.raises(SystemExit):
            invoke(update, capsys)
    capsys.readouterr()
    directory, = update.anchor.iterdir()
    assert not (directory / "result.json").exists()
    work = update.scratch / ("main-" + directory.name)
    assert (work / "batch.json").is_file()
    assert update.calls == ["stage", "stage", "build", "build"]
    return directory, work


def test_racing_verified_notification_can_finish_before_original(update, capsys, monkeypatch):
    review = events._review
    replies = []

    def check(*args):
        if not replies and list(update.anchor.glob("*/verified-batch.json")):
            monkeypatch.setattr(events, "_review", review)
            # Original builder released the engine lock but has not acquired
            # the final site lock. Simulate another notification winning it.
            replies.append(invoke(update, capsys))
        return review(*args)

    monkeypatch.setattr(events, "_review", check)
    original = invoke(update, capsys)
    assert original["decision"] == "built" and not original["duplicate"]
    assert replies == [dict(original, decision="reuse", duplicate=True)]
    assert update.calls == ["stage", "stage", "build", "build"]


def test_repeated_notification_finishes_verified_batch_after_busy_site(update, capsys, monkeypatch):
    directory, work = _finish_with_busy_site(update, capsys, monkeypatch)
    recovered = invoke(update, capsys)
    assert recovered["duplicate"] and recovered["decision"] == "reuse"
    result = directory / "result.json"
    assert recovered["main_completion"][0] == cases.sha256(result.read_bytes()).hexdigest()
    assert json.loads(result.read_bytes())["decision"] == "built"
    rows = [(role, work / "staged" / (role + ".json"), work / "built" / (role + ".json"), sealed, digest)
            for role, _, _, sealed, digest in update.options["receipts"]]
    _, proof = cases.verify(update, handoff=(directory / "handoff.json", recovered["handoff_sha256"]),
                            batch=(work / "batch.json", recovered["batch_sha256"]), receipts=rows,
                            main_completion=recovered["main_completion"])
    assert proof["event_id"] == recovered["event_id"]
    assert invoke(update, capsys) == recovered
    assert update.calls == ["stage", "stage", "build", "build"]


@pytest.mark.parametrize("fault", ["tag", "batch", "request", "regression", "checkpoint", "main"])
def test_interrupted_completion_must_recheck_original_authority(update, capsys, monkeypatch, fault):
    directory, work = _finish_with_busy_site(update, capsys, monkeypatch)
    if fault == "tag":
        update.tags.pop(next(iter(update.tags)))
    elif fault == "main":
        commit(update.repo, **{"newer": "changed"})
    else:
        paths = {"batch": work / "batch.json", "request": directory / "request.json",
                 "checkpoint": directory / "verified-batch.json",
                 "regression": update.path.parent / "regression/pytest.log"}
        assert paths[fault].exists()
        paths[fault].write_text("{}")
    with pytest.raises(SystemExit):
        invoke(update, capsys)
    assert not (directory / "result.json").exists()
    assert update.calls == ["stage", "stage", "build", "build"]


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
@pytest.mark.parametrize("cache", [True, False])
def test_changed_authority_at_completion_never_finalizes_the_event(update, capsys, monkeypatch, move, cache, tmp_path):
    if cache:
        commands, _, _ = cache_cases.simulate_cache(monkeypatch, tmp_path, engine_fd=update.engine_fd)
    run = events.batch.run_locked

    def race(*args):
        result = run(*args)
        assert result["decision"] == ("cache-only" if cache else "built")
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
        if cache:
            invoke(update, capsys, "--cache-only", "40", preview=True)
        else:
            invoke(update, capsys)
    if cache:
        assert len(commands) == 2 and not update.anchor.exists() and not list(update.scratch.iterdir())
        return
    assert update.calls.count("build") == 2
    assert not list(update.anchor.rglob("result.json"))
    assert len(list(update.scratch.rglob(".batch-progress-*"))) == 2


def reuse_after_rollback(update, capsys):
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
    return first, reused


def test_rollback_requires_explicit_resume_then_rechecks_new_epoch_and_reused_images(update, capsys):
    first, reused = reuse_after_rollback(update, capsys)
    second = invoke(update, capsys, *reused)
    assert second["decision"] == "reuse" and not second["duplicate"]
    assert second["event_id"] != first["event_id"] and update.calls.count("build") == 2
    assert invoke(update, capsys, *reused) == dict(second, duplicate=True)


@pytest.mark.parametrize("fault", ["before-report", "before-ack", "claim", "stage", "tag", "held", "modified"])
def test_all_reuse_delivery_can_finish_without_build_checkpoints(update, capsys, monkeypatch, fault):
    first, reused = reuse_after_rollback(update, capsys)
    write = events._write
    stop = "batch.json" if fault == "before-report" else "verified-batch.json"

    def interrupt(path, value):
        if path.name == stop:
            raise OSError("interrupted all-reuse batch")
        return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(events, "_write", interrupt)
        with pytest.raises(SystemExit):
            invoke(update, capsys, *reused)
    assert "interrupted all-reuse batch" in capsys.readouterr().err
    directory, = set(update.anchor.iterdir()) - {Path(first["directory"])}
    work = update.scratch / ("main-" + directory.name)
    saved = work / "batch.json"
    assert not list(work.rglob(".batch-progress-*"))
    if fault == "claim":
        (directory / "request.json").write_text("{}")
    elif fault == "stage":
        (directory / "staged.json").write_text("{}")
    elif fault == "tag":
        update.tags.clear()
    elif fault in {"held", "modified"}:
        report = json.loads(saved.read_text())
        if fault == "held":
            report["decision"] = "hold"
        else:
            report["roles"][cases.DATA]["local_id"] = cases.engine.OTHER
        saved.write_bytes(events._encode(report))
    original = cases.pin(saved) if saved.exists() else None
    run = events.batch.run_locked

    def readonly(root, options, engine_fd):
        assert options.build_directory is None
        return run(root, options, engine_fd)

    monkeypatch.setattr(events.batch, "run_locked", readonly)
    if fault in {"before-report", "before-ack"}:
        recovered = invoke(update, capsys, *reused)
        assert recovered["decision"] == "reuse" and recovered["duplicate"]
        assert recovered["main_completion"][0] == cases.pin(directory / "result.json")[1]
        assert invoke(update, capsys, *reused) == recovered
    else:
        with pytest.raises(SystemExit):
            invoke(update, capsys, *reused)
        assert not (directory / "result.json").exists() and not (directory / "verified-batch.json").exists()
    assert original is None or cases.pin(saved) == original
    assert update.calls == ["stage", "stage", "build", "build", "stage", "stage"]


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
