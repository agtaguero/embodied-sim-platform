"""Exercise all-or-hold selection with synthetic receipts and a fake Docker inventory."""

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from scripts.dev import build_image_batch as runner, site_build_evidence
from . import test_image_handoff as events, test_local_build_budget as tools, test_site_build_evidence as evidence


single = runner.single
request_case = tools.request_case
site = events.site
# The site fixture depends on this temporary Git-and-OCI fixture by name.
batch = events.batch
stage, release_case = evidence.stage, evidence.site


@pytest.fixture
def pair(request_case, monkeypatch):
    root, options, receipt, stage = request_case
    second = dict(stage, role="control", capability="control")
    other = dict(receipt, role="control", capability="control", local_id=tools.OTHER,
                 local_tag=single.expected_tag(root, second))
    receipts = {r["role"]: r for r in (receipt, other)}
    options.commit = stage["source_commit"]
    options.staged = [(*options.staged, "10"), (*tools.write(root / "second", second), "10")]
    options.existing = []
    options.build_directory = None
    options.state = options.handoff = None
    options.initial = True
    options.python_image = tools.BASE["PYTHON_IMAGE"]
    options.node_image = options.web_image = options.export_python_image = None
    calls, tags = [], {}

    def fake_build(cmd, **kw):
        assert "--offline" in cmd and "--cache-check" not in cmd and kw["check"]
        with pytest.raises(BlockingIOError):
            with single.serial(root):
                pytest.fail("Lost the shared scratch lock")
        role = cmd[cmd.index("--role") + 1]
        result = receipts[role]
        calls.append(role)
        tags[result["local_tag"]] = result["local_id"]
        tools.write(Path(cmd[cmd.index("--receipt") + 1]), result)

    monkeypatch.setattr(single.subprocess, "run", fake_build)
    monkeypatch.setattr(single.inventory, "snapshot", lambda: tools.inventory(tags, free=30 - len(tags) * 10))
    return SimpleNamespace(root=root, args=options, receipts=receipts, calls=calls, tags=tags)


def build(pair):
    pair.args.build_directory = pair.root / "out"
    pair.args.build_directory.mkdir()
    return runner.run(pair.root, pair.args)


def reuse(pair, role):
    receipt = pair.receipts[role]
    pair.tags[receipt["local_tag"]] = receipt["local_id"]
    pair.args.existing.append(tools.write(pair.root / role, receipt))


def simulate_event(pair, monkeypatch):
    pair.args.initial = False
    pair.args.state = pair.root / "releases.json"
    current = dict(decision="build", event_id="e" * 64, rebuild=sorted(pair.receipts), catalog_sha256="c" * 64,
                   roles={role: {"base_images": tools.BASE} for role in pair.receipts})
    pair.args.handoff = tools.write(pair.root / "event", current)
    monkeypatch.setattr(runner.image_handoff, "review", lambda *a, **kw: current)
    return current


@pytest.mark.parametrize("free,blocked", [(39, True), (40, False)])
def test_batch_on_one_volume_has_room_for_the_largest_concurrent_checkout(pair, monkeypatch, free, blocked):
    device = pair.root.stat().st_dev
    monkeypatch.setattr(single.inventory, "snapshot",
                        lambda: dict(tools.inventory(pair.tags, free=free - 10 * len(pair.tags)), docker_device=device))
    report = build(pair)
    assert report["decision"] == ("hold" if blocked else "built")
    assert report["blockers"] == (["shared-reserve"] if blocked else [])
    assert len(pair.calls) == (0 if blocked else 2)


@pytest.mark.parametrize("field,amount", [
    ("reserve_bytes", 11), ("max_ids", 1), ("max_tags", 1), ("max_logical_bytes", 19),
])
def test_combined_estimate_can_block_two_individually_admissible_images(pair, field, amount):
    pair.args.limits = tools.write(pair.root / "limits", {**tools.LIMITS, field: amount})
    planned = build(pair)
    assert all(r["decision"] == "build" for r in planned["roles"].values())
    assert planned["decision"] == "hold" and planned["blockers"] == [field]
    assert planned["reserved_bytes"] == 20 and planned["additional_tags"] == 2
    assert not pair.calls and not list(pair.args.build_directory.iterdir())


def test_bounded_batch_and_same_set_reuse_without_another_build(pair):
    first = runner.run(pair.root, pair.args)
    assert first["decision"] == "build" and first["additional_tags"] == 2 and not pair.calls
    result = build(pair)
    assert result["decision"] == "built" and result["built"] == pair.calls == ["worker-data", "control"]
    assert not result["deployed"]
    assert all(r["verified"] for r in result["roles"].values())
    pair.args.existing = [(str(pair.args.build_directory / (role + ".json")), item["receipt_sha256"])
                             for role, item in result["roles"].items()]
    pair.args.build_directory = None
    pair.args.limits = tools.write(pair.root / "limits", dict.fromkeys(tools.LIMITS, 0))
    again = runner.run(pair.root, pair.args)
    assert again["decision"] == "reuse" and not again["built"] and again["reserved_bytes"] == 0
    assert len(pair.calls) == 2


def test_mixed_reuse_and_build_only_charge_new_role(pair, monkeypatch):
    current = simulate_event(pair, monkeypatch)
    reuse(pair, "worker-data")
    result = build(pair)
    assert result["event_id"] == current["event_id"] and result["decision"] == "built"
    assert pair.calls == ["control"] and result["roles"]["worker-data"]["decision"] == "reuse"
    assert result["reserved_bytes"] == 10 and result["additional_tags"] == 1
    assert not (pair.args.build_directory / "worker-data.json").exists()


@pytest.mark.parametrize("failure", ["post-build-capacity", "concurrent-tag-change", "concurrent-image-change"])
@pytest.mark.parametrize("phase", ["last-build", "final-readback"])
def test_final_held_build_cannot_make_a_failed_batch_reusable(pair, monkeypatch, failure, phase):
    last = []

    def snapshot():
        tags = dict(pair.tags)
        if len(pair.calls) == 2:
            last.append(True)
        changed = len(last) >= (2 if phase == "final-readback" else 1)
        if changed and failure == "concurrent-tag-change":
            tags[tools.name(role="web")] = tools.IDENT
        free = 9 if changed and failure == "post-build-capacity" else 30
        result = tools.inventory(tags, free)
        if changed and failure == "concurrent-image-change":
            result["engine_ids"].append("sha256:" + "f" * 64)
        return result

    monkeypatch.setattr(single.inventory, "snapshot", snapshot)
    result = build(pair)
    assert result["decision"] == "hold" and result["roles"]["control"]["blockers"] == [failure]
    pair.args.existing = [(str(pair.args.build_directory / (role + ".json")), row["receipt_sha256"])
                          for role, row in result["roles"].items()]
    pair.args.build_directory = None
    replay = runner.run(pair.root, pair.args)
    assert replay["decision"] == "hold" and pair.calls == ["worker-data", "control"]


@pytest.mark.parametrize("change", ["missing", "role-cap", "stale-digest", "unknown", "repeated-stage",
                                     "repeat-receipt", "commit", "scratch", "output", "initial", "negative", "zero"])
def test_reject_before_creating_any_image_or_overwriting_a_file(pair, change):
    options = pair.args
    options.build_directory = pair.root / "out"
    options.build_directory.mkdir()
    stages = options.staged
    if change == "missing":
        pair.tags[pair.receipts["control"]["local_tag"]] = tools.OTHER
    elif change == "role-cap":
        options.limits = tools.write(pair.root / "limits", dict(tools.LIMITS, max_role_builds=0))
    elif change == "stale-digest":
        Path(stages[-1][0]).write_bytes(b"{}")
    elif change == "unknown":
        options.existing = [tools.write(pair.root / "extra", {"role": "other"})]
    elif change == "repeated-stage":
        stages.append(stages[-1])
    elif change == "repeat-receipt":
        reuse(pair, "control")
        options.existing *= 2
    elif change == "commit":
        options.commit = "b" * 40
    elif change == "scratch":
        options.scratch_free_bytes = 2**60
    elif change == "initial":
        options.state = pair.root / "releases.json"
    elif change in {"zero", "negative"}:
        stages[1] = (*stages[1][:2], "0" if change == "zero" else "-1")
    else:
        (options.build_directory / "control.json").write_text("keep")
    if change in {"missing", "role-cap", "scratch"}:
        assert runner.run(pair.root, options)["decision"] == "hold"
    else:
        with pytest.raises(ValueError):
            runner.run(pair.root, options)
    assert not pair.calls
    if change == "output":
        assert (options.build_directory / "control.json").read_text() == "keep"
    else:
        assert not list(options.build_directory.iterdir())


@pytest.mark.parametrize("change", ["hold", "deployment-review", "noop", "role", "catalog", "base", "event",
                                     "no-handoff", "no-state"])
def test_pinned_handoff_must_match_all_roles_and_every_base(pair, monkeypatch, change):
    current = simulate_event(pair, monkeypatch)
    if change == "event":
        current["event_id"] = "f" * 64
    elif change == "no-handoff":
        pair.args.handoff = None
    elif change == "no-state":
        pair.args.state = None
    else:
        if change == "role":
            current["rebuild"].append("web")
        elif change == "catalog":
            current["catalog_sha256"] = "0" * 64
        elif change == "base":
            current["roles"]["control"]["base_images"] = {}
        else:
            current["decision"] = change
        pair.args.handoff = tools.write(pair.root / "event", current)
    with pytest.raises(ValueError):
        build(pair)
    assert not pair.calls


def test_event_moved_during_first_build_preserves_receipt_and_stops_later_work(pair, monkeypatch):
    current = simulate_event(pair, monkeypatch)
    moved = dict(current, event_id="0" * 64)
    monkeypatch.setattr(runner.image_handoff, "review", lambda *a, **kw: moved if pair.calls else current)
    with pytest.raises(ValueError, match="Stale"):
        build(pair)
    assert pair.calls == ["worker-data"]
    assert json.loads((pair.args.build_directory / "worker-data.json").read_bytes()) == pair.receipts["worker-data"]


def test_failed_command_does_not_retry_or_fall_back_to_a_different_image(pair, monkeypatch):
    previous = single.subprocess.run

    def fail(command, **kw):
        if pair.calls:
            raise subprocess.CalledProcessError(1, command)
        previous(command, **kw)

    monkeypatch.setattr(single.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        build(pair)
    assert pair.calls == ["worker-data"] and (pair.args.build_directory / "worker-data.json").is_file()
    blocked = json.loads((pair.args.build_directory / "control.json").read_bytes())
    assert blocked["schema"] == single.HELD and blocked["blockers"] == ["missing-build-receipt"]
    assert blocked["expected_tag"] == pair.receipts["control"]["local_tag"]
    assert "local_id" not in blocked and "manifest_digest" not in blocked


def test_first_result_must_still_exist_during_the_final_readback(pair, monkeypatch):
    previous = single.inventory.snapshot
    after = []

    def stale():
        if len(pair.calls) == 2:
            if after:
                pair.tags.pop(pair.receipts["worker-data"]["local_tag"])
            after.append(True)
        return previous()

    monkeypatch.setattr(single.inventory, "snapshot", stale)
    with pytest.raises(ValueError, match="no matching local image"):
        build(pair)
    assert pair.calls == ["worker-data", "control"]
    last = json.loads((pair.args.build_directory / "control.json").read_bytes())
    assert last["schema"] == single.HELD and last["blockers"] == ["incomplete-readback"]


def test_actual_handoff_uses_the_accepted_release_and_rejects_an_older_commit(site, tmp_path):
    head = events.materials.change(site.repo, events.DATA)
    record = events.plan(site, head)
    options = SimpleNamespace(
        commit=head, state=site.path_state, initial=False, handoff=tools.write(tmp_path / "proof-event", record),
        inputs=(str(site.order), site.pin), extend_catalog=[], python_image=site.image.ref,
        node_image=None, web_image=None, export_python_image=None,
    )
    stage = {"base_images": record["roles"]["worker-data"]["base_images"],
             "material_catalog": {"sha256": record["catalog_sha256"]}}
    jobs = {"worker-data": SimpleNamespace(staged=tools.write(tmp_path / "job-stage", stage))}
    assert runner.event(site.repo, options, jobs) == record["event_id"]
    events.materials.change(site.repo, "docs/new.md")
    with pytest.raises(ValueError, match="main"):
        runner.event(site.repo, options, jobs)


def test_cli_reports_aggregate_hold_without_running_docker_build(pair, capsys, monkeypatch):
    monkeypatch.setattr(single.build, "ROOT", pair.root)
    limits = tools.write(pair.root / "limits", dict(tools.LIMITS, max_ids=1))
    args = ["--initial", "--commit", tools.COMMIT, "--inputs", *pair.args.inputs, "--limits", *limits,
            "--scratch-directory", str(pair.root), "--scratch-free-bytes", "1"]
    for item in pair.args.staged:
        args.extend(("--staged", *item))
    assert runner.main(args) == 1 and not pair.calls
    result = json.loads(capsys.readouterr().out)
    assert result["blockers"] == ["max_ids"] and result["additional_tags"] == 2


def checkpoint(capsys):
    messages = capsys.readouterr()
    pins = [json.loads(line) for line in messages.err.splitlines() if line.startswith("{")]
    return pins[-1]["batch_progress"], pins[-1]["sha256"]


def interrupted(pair, monkeypatch, capsys):
    pair.args.record_progress = True
    original = single.subprocess.run

    def fail_second(command, **kwargs):
        if pair.calls:
            raise subprocess.CalledProcessError(1, command)
        original(command, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(single.subprocess, "run", fail_second)
        with pytest.raises(subprocess.CalledProcessError):
            build(pair)
    pair.args.record_progress = False
    pair.args.resume = checkpoint(capsys)
    pair.args.build_directory = pair.root / "retry"
    pair.args.build_directory.mkdir()


def test_pinned_progress_recovers_only_verified_prefix_and_preserves_report_contract(pair, monkeypatch, capsys):
    current = simulate_event(pair, monkeypatch)
    interrupted(pair, monkeypatch, capsys)
    original = {path: path.read_bytes() for path in (pair.root / "out").iterdir()}
    held = json.loads(original[pair.root / "out/control.json"])
    assert held["schema"] == single.HELD and held["blockers"] == ["missing-build-receipt"]
    assert [item["role"] for item in single.pinned(*pair.args.resume)["receipts"]] == ["worker-data"]
    with single.serial(pair.root):
        with pytest.raises(BlockingIOError):
            runner.run(pair.root, pair.args)
    result = runner.run(pair.root, pair.args)
    assert result["built"] == ["control"] and result["roles"]["worker-data"]["decision"] == "reuse"
    assert result["reserved_bytes"] == 10 and pair.calls == ["worker-data", "control"]
    assert all(path.read_bytes() == raw for path, raw in original.items())
    event = dict(current, source_commit=tools.COMMIT, inputs_sha256=pair.args.inputs[1])
    site_build_evidence._batch(result, event, tools.LIMITS, pair.args.limits[1])

    pair.args.resume = checkpoint(capsys)
    pair.args.build_directory = pair.root / "third"
    pair.args.build_directory.mkdir()
    replay = runner.run(pair.root, pair.args)
    assert replay["decision"] == "reuse" and not replay["built"] and not replay["deployed"]
    assert pair.calls == ["worker-data", "control"] and not list(pair.args.build_directory.iterdir())
    site_build_evidence._batch(replay, event, tools.LIMITS, pair.args.limits[1])


@pytest.mark.parametrize("change", ["limits", "peak", "reserve", "scratch", "order", "stage", "input", "existing",
                                    "base", "extensions", "mode", "state", "event", "main"])
def test_progress_is_bound_to_the_original_request_and_current_site(pair, monkeypatch, capsys, change):
    current = simulate_event(pair, monkeypatch)
    interrupted(pair, monkeypatch, capsys)
    options = pair.args
    if change == "limits":
        options.limits = tools.write(pair.root / "limits", dict(tools.LIMITS, max_ids=99))
    elif change == "peak":
        options.staged[-1] = (*options.staged[-1][:2], "9")
    elif change == "reserve":
        options.scratch_free_bytes -= 1
    elif change == "scratch":
        options.scratch_directory = pair.root / "other"
        options.scratch_directory.mkdir()
    elif change == "order":
        options.staged.reverse()
    elif change == "stage":
        stage = single.pinned(*options.staged[-1][:2])
        options.staged[-1] = (*tools.write(pair.root / "second", dict(stage, target="different")), "10")
    elif change == "input":
        options.inputs = (options.inputs[0], "5" * 64)
    elif change == "existing":
        reuse(pair, "worker-data")
    elif change == "base":
        options.node_image = tools.BASE["PYTHON_IMAGE"]
    elif change == "extensions":
        options.extend_catalog.append((str(pair.root / "more"), "4" * 64))
    elif change == "mode":
        options.initial, options.handoff, options.state = True, None, None
    elif change == "state":
        options.state = pair.root / "another/releases.json"
    elif change == "event":
        current["event_id"] = "1" * 64
        options.handoff = tools.write(pair.root / "event", current)
    else:
        current["event_id"] = "2" * 64
    with pytest.raises(ValueError, match="Stale|complete request"):
        runner.run(pair.root, options)
    assert pair.calls == ["worker-data"] and not list(options.build_directory.iterdir())


@pytest.mark.parametrize("change", ["pin", "missing", "new-output", "pending", "incomplete", "receipt", "link", "field",
                                    "role", "identifier", "held", "old-directory", "tag", "lost"])
def test_missing_or_divergent_progress_never_recreates_a_receipt(pair, monkeypatch, capsys, change):
    interrupted(pair, monkeypatch, capsys)
    options = pair.args
    path = Path(options.resume[0])
    receipt = path.parent / "worker-data.json"
    if change == "pin":
        options.resume = (str(path), "0" * 64)
    elif change == "missing":
        receipt.rename(path.parent / "removed")
    elif change == "new-output":
        tools.write(path.parent / "control.json", pair.receipts["control"])
    elif change == "pending":
        (path.parent / (single.inventory.PENDING + "unknown")).mkdir()
    elif change == "incomplete":
        tools.write(path.parent / "control.json", dict(schema=single.HELD, blockers=["incomplete-readback"]))
    elif change == "receipt":
        receipt.write_bytes(receipt.read_bytes() + b" ")
    elif change == "link":
        saved = receipt.rename(pair.root / "saved")
        receipt.symlink_to(saved)
    elif change == "old-directory":
        options.build_directory = path.parent
    elif change == "tag":
        pair.tags[pair.receipts["worker-data"]["local_tag"]] = tools.OTHER
    elif change == "lost":
        pair.tags.clear()
    else:
        data = single.pinned(*options.resume)
        row = data["receipts"][0]
        if change == "role":
            row["role"] = "control"
        elif change == "field":
            del row["sha256"]
        elif change == "identifier":
            row["local_id"] = tools.OTHER
        else:
            row["sha256"] = tools.write(receipt, dict(pair.receipts["worker-data"], schema=single.HELD))[1]
        options.resume = tools.write(path, data)
    with pytest.raises(ValueError):
        runner.run(pair.root, options)
    assert pair.calls == ["worker-data"] and not list((pair.root / "retry").iterdir())


def test_no_recovery_from_a_tag_loaded_before_the_failed_command_returned(pair, monkeypatch, capsys):
    interrupted(pair, monkeypatch, capsys)
    pair.tags[pair.receipts["control"]["local_tag"]] = tools.OTHER
    held = runner.run(pair.root, pair.args)
    assert held["decision"] == "hold" and pair.calls == ["worker-data"]
    assert held["roles"]["control"]["blockers"] == ["existing-receipt-required"]
    assert not list(pair.args.build_directory.iterdir())


@pytest.mark.parametrize("reason", ["post-build-capacity", "concurrent-tag-change"])
def test_progress_never_uses_a_held_suffix_even_if_the_tag_disappears(pair, monkeypatch, capsys, reason):
    def inventory():
        tags = dict(pair.tags)
        if len(pair.calls) == 2:
            if reason == "post-build-capacity":
                return tools.inventory(tags, free=9)
            tags[tools.name(role="web")] = tools.IDENT
        return tools.inventory(tags)

    pair.args.record_progress = True
    with monkeypatch.context() as patch:
        patch.setattr(single.inventory, "snapshot", inventory)
        result = build(pair)
    assert result["decision"] == "hold" and result["roles"]["control"]["blockers"] == [reason]
    pair.tags.pop(pair.receipts["control"]["local_tag"])
    pair.args.record_progress = False
    pair.args.resume = checkpoint(capsys)
    pair.args.build_directory = pair.root / "retry"
    pair.args.build_directory.mkdir()
    with pytest.raises(ValueError, match="unaccounted"):
        runner.run(pair.root, pair.args)
    assert pair.calls == ["worker-data", "control"] and not list(pair.args.build_directory.iterdir())


@pytest.mark.parametrize("fault", ["post-build-capacity", "concurrent-tag-change", "incomplete-readback",
                                   "missing-directory", "later-checkpoint"])
def test_old_prefix_cannot_skip_a_different_resume_directory(pair, monkeypatch, capsys, fault):
    simulate_event(pair, monkeypatch)
    interrupted(pair, monkeypatch, capsys)
    second = pair.args.build_directory
    inventory = single.inventory.snapshot

    def changed():
        if len(pair.calls) == 2:
            if fault in {"post-build-capacity", "missing-directory"}:
                return tools.inventory(pair.tags, free=9)
            if fault == "concurrent-tag-change":
                return tools.inventory({**pair.tags, tools.name(role="web"): tools.IDENT})
        return inventory()

    with monkeypatch.context() as patch:
        patch.setattr(single.inventory, "snapshot", changed)
        if fault == "incomplete-readback":
            def interrupt(*args):
                raise OSError("interrupted")
            patch.setattr(single, "growth_blockers", interrupt)
            with pytest.raises(OSError, match="interrupted"):
                runner.run(pair.root, pair.args)
        else:
            result = runner.run(pair.root, pair.args)
            assert result["decision"] == ("built" if fault == "later-checkpoint" else "hold")
    if fault != "later-checkpoint":
        held = json.loads((second / "control.json").read_bytes())
        assert held["schema"] == single.HELD
        assert held["blockers"] == ["post-build-capacity" if fault == "missing-directory" else fault]
    if fault == "missing-directory":
        second.rename(pair.root / "offline")
    pair.tags.pop(pair.receipts["control"]["local_tag"])
    pair.args.build_directory = pair.root / "third"
    pair.args.build_directory.mkdir()
    with pytest.raises(ValueError, match="resume|continuation"):
        runner.run(pair.root, pair.args)
    assert pair.calls == ["worker-data", "control"] and not list(pair.args.build_directory.iterdir())


def test_repeated_missing_intent_is_recoverable_when_no_tag_was_created(pair, monkeypatch, capsys):
    interrupted(pair, monkeypatch, capsys)
    second = pair.args.build_directory

    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    with monkeypatch.context() as patch:
        patch.setattr(single.subprocess, "run", fail)
        with pytest.raises(subprocess.CalledProcessError):
            runner.run(pair.root, pair.args)
    raw = (second / "control.json").read_bytes()
    assert json.loads(raw)["blockers"] == ["missing-build-receipt"]
    pair.args.build_directory = pair.root / "next"
    pair.args.build_directory.mkdir()
    result = runner.run(pair.root, pair.args)
    assert result["built"] == ["control"] and pair.calls == ["worker-data", "control"]
    assert (second / "control.json").read_bytes() == raw
    pair.args.resume = checkpoint(capsys)
    pair.args.build_directory = pair.root / "readback"
    pair.args.build_directory.mkdir()
    assert runner.run(pair.root, pair.args)["decision"] == "reuse"
    assert not list(pair.args.build_directory.iterdir())


@pytest.mark.parametrize("failure", ["before-launch", "changed-index", "link"])
def test_resume_records_attempt_durably_before_starting_builder(pair, monkeypatch, capsys, failure):
    interrupted(pair, monkeypatch, capsys)
    begin = runner.build_batch_progress.Progress.before_build

    def crash(self, *args):
        begin(self, *args)
        index, = pair.root.glob(".batch-resume-*")
        entry, = index.iterdir()
        assert entry.read_text() == str(pair.args.build_directory)
        if failure == "changed-index":
            entry.write_text(str(pair.root / "out"))
        elif failure == "link":
            index.rename(pair.root / "moved-index")
            index.symlink_to(pair.root / "moved-index", target_is_directory=True)
        raise OSError("interrupted before builder")

    with monkeypatch.context() as patch:
        patch.setattr(runner.build_batch_progress.Progress, "before_build", crash)
        with pytest.raises(OSError, match="interrupted before builder"):
            runner.run(pair.root, pair.args)
    assert not list(pair.args.build_directory.iterdir())
    pair.args.build_directory = pair.root / "next"
    pair.args.build_directory.mkdir()
    with pytest.raises(ValueError, match="resume|continuation"):
        runner.run(pair.root, pair.args)
    assert pair.calls == ["worker-data"] and not list(pair.args.build_directory.iterdir())


def test_progress_respects_original_explicit_reuse_on_every_attempt(pair, capsys):
    reuse(pair, "worker-data")
    pair.args.record_progress = True
    assert build(pair)["built"] == ["control"]
    pair.args.record_progress = False
    pair.args.resume = checkpoint(capsys)
    pair.args.build_directory = pair.root / "retry"
    pair.args.build_directory.mkdir()
    assert runner.run(pair.root, pair.args)["decision"] == "reuse"
    pair.args.existing.clear()
    with pytest.raises(ValueError, match="complete request"):
        runner.run(pair.root, pair.args)
    assert pair.calls == ["control"]


def test_checkpoint_write_cannot_replace_a_racing_file(pair, monkeypatch):
    pair.args.record_progress = True
    original = single.subprocess.run
    occupied = pair.root / "out/.batch-progress-0001"

    def race(*args, **kwargs):
        original(*args, **kwargs)
        occupied.write_bytes(b"keep")

    monkeypatch.setattr(single.subprocess, "run", race)
    with pytest.raises(FileExistsError):
        build(pair)
    assert pair.calls == ["worker-data"] and occupied.read_bytes() == b"keep"


def test_cli_progress_requires_opt_in_pinned_latest_and_fresh_directory(pair, monkeypatch, capsys):
    monkeypatch.setattr(single.build, "ROOT", pair.root)
    args = ["--initial", "--commit", tools.COMMIT, "--inputs", *pair.args.inputs, "--limits", *pair.args.limits,
            "--scratch-directory", str(pair.root), "--scratch-free-bytes", "10"]
    for item in pair.args.staged:
        args.extend(("--staged", *item))
    with pytest.raises(SystemExit):
        runner.main([*args, "--record-progress"])
    assert not pair.calls
    capsys.readouterr()
    out, again = pair.root / "one", pair.root / "two"
    out.mkdir()
    again.mkdir()
    assert runner.main([*args, "--build-directory", str(out), "--record-progress"]) == 0
    first = capsys.readouterr()
    pins = list(map(json.loads, first.err.splitlines()))
    assert len(pins) == 2 and json.loads(first.out)["decision"] == "built"
    retry = [*args, "--build-directory", str(again), "--resume"]
    with pytest.raises(SystemExit):
        runner.main([*retry, pins[0]["batch_progress"], pins[0]["sha256"]])
    assert "Stale checkpoint" in capsys.readouterr().err
    assert runner.main([*retry, pins[-1]["batch_progress"], pins[-1]["sha256"]]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "reuse" and not list(again.iterdir())
    assert pair.calls == ["worker-data", "control"]


def test_real_offline_receipts_still_match_the_original_sealed_evidence_after_resume(
        release_case, tmp_path, monkeypatch, capsys):
    case = release_case
    case.tags.clear()
    first, second = tmp_path / "out", tmp_path / "retry"
    first.mkdir()
    second.mkdir()
    original = single.subprocess.run

    def stop_before_load(command, **kwargs):
        if "--role" in command and evidence.DATA in command:
            raise subprocess.CalledProcessError(1, command)
        return original(command, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(single.subprocess, "run", stop_before_load)
        with pytest.raises(SystemExit) as exc:
            runner.main([*case.args, "--build-directory", str(first), "--record-progress"])
        assert exc.value.code == 2
    resume = checkpoint(capsys)
    assert runner.main([*case.args, "--build-directory", str(second), "--resume", *resume]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["built"] == [evidence.DATA]
    receipts = [(role, staged, (second if role == evidence.DATA else first) / local.name, sealed, digest)
                for role, staged, local, sealed, digest in case.options["receipts"]]
    _, pins = evidence.verify(case, batch=tools.write(tmp_path / "resumed", report), receipts=receipts)
    assert pins["receipts"] == evidence.verify(case)[1]["receipts"]
