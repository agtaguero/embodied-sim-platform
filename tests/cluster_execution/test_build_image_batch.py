"""Exercise all-or-hold selection with synthetic receipts and a fake Docker inventory."""

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from scripts.dev import build_image_batch as runner
from . import test_image_handoff as events, test_local_build_budget as tools


single = runner.single
request_case = tools.request_case
site = events.site
# The site fixture depends on this temporary Git-and-OCI fixture by name.
batch = events.batch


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


@pytest.mark.parametrize("failure", ["post-build-capacity", "concurrent-tag-change"])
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
        return tools.inventory(tags, free)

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
