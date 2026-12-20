"""Bound new workstation builds. All commands and images in the tests are synthetic."""

from contextlib import nullcontext
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.dev import build_staged_image as runner, local_build_inventory as inv, local_image_store as store


COMMIT = "a" * 40
IDENT = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64
LIMITS = dict(max_tags=6, max_ids=5, max_role_builds=2, max_role_checks=2, max_logical_bytes=40, reserve_bytes=10)
BASE = {"PYTHON_IMAGE": "example@sha256:" + "d" * 64}


def name(kind="build", key="e", role="worker-data"):
    return f"{inv.PREFIX}{role}:{kind}-20261220-g{COMMIT[:12]}-{key * 12}"


def inventory(tags, free=30, *, revision=COMMIT):
    items = {i: dict(size=10, user="1000:1000", revision=revision, platform="linux/amd64")
             for tag, i in tags.items() if tag.startswith(inv.PREFIX)}
    return inv.summarize(tags, items, set(), free)


def test_unique_ids_are_counted_once_even_with_container_and_external_alias(monkeypatch):
    cold, warm = name("check-run-cold"), name("check-run-warm")
    rows = [dict(Repository=ref.split(":")[0], Tag=ref.split(":")[1], ID=IDENT)
            for ref in [cold, warm, "other:stable"]]
    seen = []

    def fake(*args):
        seen.append(args[:2])
        assert args[0] in {"info", "image", "container"}
        if args[0] == "info":
            return ["/"]
        if args[:2] == ("image", "ls"):
            return list(map(json.dumps, [*rows, rows[0], dict(Repository="<none>", Tag="<none>", ID=OTHER)]))
        if args[:2] == ("image", "inspect"):
            assert args[-1] == IDENT
            return [f'{IDENT} 10 linux/amd64 "1000:1000" "{COMMIT}"']
        if args[:2] == ("container", "ls"):
            return ["1" * 64]
        assert args[:2] == ("container", "inspect")
        return [IDENT]

    monkeypatch.setattr(inv.offline_docker, "require_local_engine", lambda: None)
    monkeypatch.setattr(inv, "docker", fake)
    data = inv.snapshot()
    assert data["tags"] == 2 and data["ids"] == 1 and data["logical_bytes"] == 10
    assert data["engine_ids"] == sorted([IDENT, OTHER])
    row = data["objects"][IDENT]
    assert row["expected_metadata"] and row["container"] and row["other_aliases"] == 1
    assert row["tags"] == [cold, warm] and "other:stable" not in json.dumps(data)
    assert seen.count(("image", "ls")) == 2


@pytest.mark.parametrize("change", ["tags", "containers", "untagged"])
def test_moving_inventory_does_not_yield_a_plan(monkeypatch, change):
    monkeypatch.setattr(inv.offline_docker, "require_local_engine", lambda: None)
    value = dict(Repository="other", Tag="stable", ID=IDENT) if change == "tags" else (
        dict(Repository="<none>", Tag="<none>", ID=OTHER))
    rows = iter([[], [] if change == "containers" else [json.dumps(value)]])
    monkeypatch.setattr(inv, "docker", lambda *args: ["/"] if args[0] == "info" else next(rows))
    containers = iter([set(), {IDENT} if change == "containers" else set()])
    monkeypatch.setattr(inv, "_containers", lambda: next(containers))
    with pytest.raises(ValueError, match="changed"):
        inv.snapshot()


@pytest.mark.parametrize("field", ["max_tags", "max_ids", "max_role_builds", "max_role_checks",
                                   "max_logical_bytes", "reserve_bytes"])
def test_limit_boundary_and_existing_images(field):
    kind = "check-fixture-cold" if field == "max_role_checks" else "build"
    tag, another = name(kind), name(kind, "f")
    state = inventory({tag: IDENT})
    amount = {"max_logical_bytes": 30, "reserve_bytes": 10}.get(field, 2)
    assert inv.decide(state, another, {**LIMITS, field: amount}, 20)["decision"] == "build"
    limits = {**LIMITS, field: amount + (1 if field == "reserve_bytes" else -1)}
    assert inv.decide(state, another, limits, 20)["blockers"] == [field]
    assert inv.decide(state, tag, limits, 20)["decision"] == "existing"


@pytest.mark.parametrize("bad", [{"max_tags": -1}, {"reserve_bytes": True}, {"extra": 0},
                                 {"max_ids": 2.0}, {"max_role_checks": "4"}])
def test_limits_do_not_accept_loose_types_or_unknown_fields(bad):
    with pytest.raises(ValueError):
        inv.decide(inventory({}), name(), {**LIMITS, **bad}, 20)


def test_unknown_project_tag_or_wrong_label_is_not_a_free_slot():
    for state in [inventory({name(): IDENT}, revision="b" * 40),
                  inventory({inv.PREFIX + "worker-data:temp": IDENT})]:
        assert inv.decide(state, name(), LIMITS, 10)["blockers"] == ["unexpected-image-metadata"]
        assert inv.decide(state, name(key="f"), LIMITS, 10)["decision"] == "hold"
        assert inv.decide(state, name(role="web"), LIMITS, 10)["decision"] == "build"


def write(path, data):
    raw = json.dumps(data, sort_keys=True).encode()
    path.write_bytes(raw)
    return str(path), sha256(raw).hexdigest()


@pytest.fixture
def request_case(tmp_path, monkeypatch):
    # No Docker or system-wide build slot is needed for these simulated inventories.
    monkeypatch.setattr(runner, "engine_lock", lambda: nullcontext(55))
    stage = dict(schema="sim-platform-staged-materials.v1", source_commit=COMMIT, role="worker-data",
                 capability="cpu-data", base_images=BASE, material_catalog={"sha256": "c" * 64},
                 local_bases={"inputs_sha256": "f" * 64}, base_images_checked=False, target_interpreter_checked=False)
    options = SimpleNamespace(staged=write(tmp_path / "staged", stage), limits=write(tmp_path / "limits", LIMITS),
                              inputs=(str(tmp_path / "inputs"), "f" * 64), extend_catalog=[], cache_check=None,
                              cold=False, scratch_directory=tmp_path, peak_bytes=20, existing=None, build=None,
                              scratch_free_bytes=10)
    monkeypatch.setattr(runner.build, "git", lambda root, *cmd: "2026-12-20" if "--format=%cs" in cmd else "1234")
    monkeypatch.setattr(runner, "inspect_stage", lambda *args: (tmp_path / "manifest", tmp_path, {}))
    monkeypatch.setattr(runner.staging, "builder", lambda *a, **kwargs: tmp_path / "builder")
    monkeypatch.setattr(runner.docker, "check_build", lambda *args: None)
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: pytest.fail("Unexpected build"))
    tag = runner.expected_tag(tmp_path, stage)
    receipt = {k: v for k, v in stage.items() if k not in runner.MARKERS}
    receipt.update(schema="sim-platform-local-image.v1", local_tag=tag, local_id=IDENT)
    monkeypatch.setattr(inv, "snapshot", lambda: inventory({tag: IDENT}))
    return tmp_path, options, receipt, stage


def test_existing_request_needs_original_receipt_and_base_check(request_case, monkeypatch):
    root, options, receipt, _ = request_case
    calls = []
    monkeypatch.setattr(runner.docker, "check_build", lambda *args: calls.append(args))
    assert runner.run(root, options)["blockers"] == ["existing-receipt-required"]
    options.existing = write(root / "proof", receipt)
    result = runner.run(root, options)
    assert result["decision"] == "reuse" and result["verified"] and not result["built"] and not result["deployed"]
    assert calls[0][-1] == IDENT
    (root / "proof").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Receipt"):
        runner.run(root, options)


@pytest.mark.parametrize("change", [dict(local_id=OTHER), dict(local_tag=name()), dict(source_commit="b" * 40),
                                    dict(build_check={}), dict(schema="sim-platform-image-receipt.v1"),
                                    dict(base_images={}), dict(manifest_digest=IDENT)])
def test_do_not_reissue_receipts_from_partial_matches(request_case, change):
    root, options, receipt, _ = request_case
    options.existing = write(root / "proof", {**receipt, **change})
    with pytest.raises(ValueError):
        runner.run(root, options)


def test_cold_and_warm_have_different_tags_even_when_id_is_the_same(request_case, monkeypatch):
    root, options, receipt, stage = request_case
    options.cache_check = "probe"
    options.cold = True
    cold = runner.expected_tag(root, stage, "probe", True)
    warm = runner.expected_tag(root, stage, "probe")
    assert cold != warm
    monkeypatch.setattr(inv, "snapshot", lambda: inventory({cold: IDENT, warm: IDENT}))
    receipt.update(local_tag=cold, build_check=dict(namespace="probe", source_date_epoch=1234, layers_disabled=True))
    options.existing = write(root / "proof", receipt)
    assert runner.run(root, options)["decision"] == "reuse"
    options.cold = False
    receipt.update(local_tag=warm)
    options.existing = write(root / "proof", receipt)
    with pytest.raises(ValueError, match="Cache check"):
        runner.run(root, options)


def test_builds_require_explicit_target_and_scratch_lock(request_case, monkeypatch):
    root, options, _, _ = request_case
    monkeypatch.setattr(inv, "snapshot", lambda: inventory({}))
    plan = runner.run(root, options)
    assert plan["decision"] == "build" and not plan["built"] and not plan["verified"]
    with runner.serial(root):
        with pytest.raises(BlockingIOError):
            runner.run(root, options)
    options.build = root / "limits"
    with pytest.raises(ValueError, match="new receipt"):
        runner.run(root, options)
    options.build = root / "new"
    options.scratch_free_bytes = 2**60
    assert runner.run(root, options)["blockers"] == ["scratch-reserve"]
    options.peak_bytes = 30
    assert runner.run(root, options)["blockers"] == ["reserve_bytes"]


def test_same_workstation_lock_across_processes_and_scratch_directories(tmp_path, monkeypatch):
    second = tmp_path / "another"
    second.mkdir()
    identity = b"\0sim-platform.build.test." + os.urandom(16)
    monkeypatch.setattr(runner.docker, "ENGINE_LOCK", identity)
    check = """from scripts.dev import build_staged_image as runner
import sys
from pathlib import Path
runner.docker.ENGINE_LOCK = bytes.fromhex(sys.argv[2])
try:
    with runner.serial(Path(sys.argv[1])):
        pass
except BlockingIOError:
    sys.exit(23)
"""
    command = [sys.executable, "-B", "-c", check, str(second), identity.hex()]
    env = dict(os.environ, TMPDIR=str(second), XDG_RUNTIME_DIR=str(second), HOME=str(second))
    with runner.serial(tmp_path):
        assert subprocess.run(command, env=env, cwd=runner.build.ROOT, timeout=10).returncode == 23
    assert subprocess.run(command, env=env, cwd=runner.build.ROOT, timeout=10).returncode == 0
    assert not list(second.iterdir())


@pytest.mark.parametrize("reason", [errno.EADDRINUSE, errno.EPERM])
def test_engine_lock_cannot_fall_back_to_only_a_directory_lock(tmp_path, monkeypatch, reason):
    class Occupied:
        def bind(self, name):
            assert name == runner.docker.ENGINE_LOCK and name.startswith(b"\0")
            raise OSError(reason, "unavailable")

    backend = SimpleNamespace(AF_UNIX=1, SOCK_DGRAM=2, socket=lambda *_: nullcontext(Occupied()))
    monkeypatch.setattr(runner.docker, "socket", backend)
    with pytest.raises(BlockingIOError if reason == errno.EADDRINUSE else PermissionError):
        with runner.serial(tmp_path):
            pytest.fail("Cannot work without the system-wide build slot")


@pytest.mark.parametrize("failure", ["post-build-capacity", "concurrent-tag-change"])
def test_a_stopped_build_cannot_be_replayed_as_existing(request_case, monkeypatch, failure):
    root, options, receipt, _ = request_case
    path = options.build = root / "new"
    calls = []

    def fake_build(command, **kwargs):
        calls.append(command)
        write(Path(command[command.index("--receipt") + 1]), receipt)

    def snapshot():
        if not calls:
            return inventory({})
        tags = {receipt["local_tag"]: IDENT}
        if failure == "concurrent-tag-change":
            tags[name(role="web")] = OTHER
        return inventory(tags, free=9 if failure == "post-build-capacity" else 30)

    monkeypatch.setattr(runner.subprocess, "run", fake_build)
    monkeypatch.setattr(inv, "snapshot", snapshot)
    first = runner.run(root, options)
    assert first["decision"] == "hold" and first["blockers"] == [failure]
    evidence = runner.pinned(path, first["receipt_sha256"])
    assert evidence["schema"] == runner.HELD and evidence["blockers"] == [failure]
    assert json.loads(evidence["original_json"]) == receipt
    assert sha256(evidence["original_json"].encode()).hexdigest() == evidence["original_sha256"]
    with pytest.raises(ValueError, match="Only a local build receipt"):
        store.seal(root, evidence, 1024, 0)
    options.build = None
    options.existing = str(path), first["receipt_sha256"]
    again = runner.run(root, options)
    assert again["decision"] == "hold" and not again["verified"] and len(calls) == 1


@pytest.mark.parametrize("failure", ["builder", "interrupted", "inventory", "destination"])
def test_no_ordinary_receipt_visible_before_readback_or_after_an_error(request_case, monkeypatch, failure):
    root, options, receipt, _ = request_case
    target = options.build = root / "checked.json"
    provisional = []

    def fake_build(command, **kwargs):
        path = Path(command[command.index("--receipt") + 1])
        assert path.parent != root and not target.exists()
        provisional.append(write(path, receipt))
        if failure == "builder":
            raise subprocess.CalledProcessError(1, command)

    def snapshot():
        assert not target.exists()
        if not provisional:
            return inventory({})
        if failure == "inventory":
            raise ValueError("Unavailable inventory")
        if failure == "interrupted":
            raise KeyboardInterrupt
        target.write_bytes(b"keep the other invocation")
        return inventory({receipt["local_tag"]: IDENT})

    monkeypatch.setattr(runner.subprocess, "run", fake_build)
    monkeypatch.setattr(inv, "snapshot", snapshot)
    error = {"builder": subprocess.CalledProcessError, "interrupted": KeyboardInterrupt,
             "inventory": ValueError, "destination": FileExistsError}
    with pytest.raises(error[failure]):
        runner.run(root, options)
    assert not Path(provisional[0][0]).exists()
    if failure == "destination":
        assert target.read_bytes() == b"keep the other invocation"
    else:
        evidence = json.loads(target.read_bytes())
        assert evidence["schema"] == runner.HELD and evidence["blockers"] == ["incomplete-readback"]
        assert evidence["original_sha256"] == provisional[0][1]


@pytest.mark.parametrize("mode", ["before-load", "after-load", "interrupt", "bad-output", "destination"])
def test_missing_receipt_keeps_an_intent_but_never_infers_success(request_case, monkeypatch, mode):
    root, options, receipt, stage = request_case
    target = options.build = root / "new.json"
    tag = receipt["local_tag"]
    calls, tags = [], {}
    observed = []

    def stop(command, **kwargs):
        calls.append(command)
        pending = Path(command[command.index("--receipt") + 1])
        marker = pending.parent / "request.json"
        # Even an abrupt stop must leave enough to find the prospective tag.
        observed.append(marker.read_bytes() if marker.is_file() else None)
        assert not target.exists()
        if mode != "before-load":
            tags[tag] = IDENT
        if mode == "destination":
            target.write_bytes(b"concurrent")
        if mode == "bad-output":
            pending.symlink_to(options.staged[0])
        if mode == "interrupt":
            raise KeyboardInterrupt
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(runner.subprocess, "run", stop)
    monkeypatch.setattr(inv, "snapshot", lambda: inventory(tags))
    with pytest.raises(KeyboardInterrupt if mode == "interrupt" else subprocess.CalledProcessError):
        runner.run(root, options)
    assert observed[0] is not None
    if mode == "destination":
        assert target.read_bytes() == b"concurrent"
        return
    assert target.read_bytes() == observed[0]
    evidence = json.loads(observed[0])
    assert evidence == dict(schema=runner.HELD, blockers=["missing-build-receipt"], role=stage["role"],
                            source_commit=COMMIT, expected_tag=tag, staged_sha256=options.staged[1],
                            limits_sha256=options.limits[1])
    with pytest.raises(ValueError, match="Only a local build receipt"):
        store.seal(root, evidence, 1024, 0)
    options.build = None
    again = runner.run(root, options)
    if tags:
        assert again["blockers"] == ["existing-receipt-required"]
        options.existing = str(target), sha256(target.read_bytes()).hexdigest()
        assert runner.run(root, options)["blockers"] == ["held-build-receipt"]
    else:
        assert again["decision"] == "build" and not again["built"]
    assert len(calls) == 1


@pytest.mark.parametrize("failure", ["before", "output", "link"])
def test_out_of_space_keeps_the_build_error_and_does_not_publish(request_case, monkeypatch, capsys, failure):
    root, options, receipt, _ = request_case
    target = options.build = root / "new.json"
    original, calls = runner._write_new, []

    def limited(path, raw):
        if path.name == ("request.json" if failure == "before" else "checked"):
            raise OSError(errno.ENOSPC, "full")
        original(path, raw)

    def emit(command, **kwargs):
        calls.append(command)
        write(Path(command[command.index("--receipt") + 1]), receipt)

    def full(*args):
        raise OSError(errno.EDQUOT, "cannot link")

    monkeypatch.setattr(runner, "_write_new", limited)
    if failure == "link":
        monkeypatch.setattr(os, "link", full)
    monkeypatch.setattr(runner.subprocess, "run", emit)
    monkeypatch.setattr(inv, "snapshot", lambda: inventory({receipt["local_tag"]: IDENT} if calls else {}))
    with pytest.raises(OSError) as err:
        runner.run(root, options)
    assert err.value.errno == errno.ENOSPC and len(calls) == int(failure != "before")
    if failure == "output":
        held = json.loads(target.read_bytes())
        assert held["schema"] == runner.HELD and "local_id" not in held
    else:
        assert not target.exists()
    if failure == "link":
        assert receipt["local_tag"] in capsys.readouterr().err


def test_a_private_file_from_an_abruptly_stopped_builder_is_not_reusable(request_case):
    root, options, receipt, _ = request_case
    interrupted = root / (runner.inventory.PENDING + "interrupted")
    interrupted.mkdir()
    options.existing = write(interrupted / "unverified", receipt)
    assert runner.run(root, options)["blockers"] == ["held-build-receipt"]


def test_single_load_reserves_both_copies_before_writing_on_the_same_volume(request_case, monkeypatch):
    root, options, _, _ = request_case
    options.build = root / "result"
    options.scratch_free_bytes = 25
    monkeypatch.setattr(inv, "snapshot", lambda: dict(inventory({}, free=64), docker_device=root.stat().st_dev))
    monkeypatch.setattr(runner.subprocess, "run", lambda *_args, **_kw: pytest.fail("Unreserved image load"))
    assert runner.run(root, options)["blockers"] == ["shared-reserve"]
    assert not options.build.exists()


@pytest.mark.parametrize("reserve_ok", [True, False])
def test_single_serialized_offline_command_and_capacity_readback(request_case, monkeypatch, reserve_ok):
    root, options, receipt, stage = request_case
    options.build = root / "new"
    seen = []

    def build_command(command, **kwargs):
        seen.append(command)
        assert "--offline" in command and "--cache-check" not in command
        assert command[command.index("--local-bases") + 2] == "f" * 64
        assert command[command.index("--expected-stage-sha256") + 1] == runner.release.fingerprint(stage)
        assert command[command.index("--python-image") + 1] == BASE["PYTHON_IMAGE"]
        assert kwargs["check"]
        assert kwargs["pass_fds"] == (55,)
        assert command[command.index("--engine-lock-fd") + 1] == "55"
        write(Path(command[command.index("--receipt") + 1]), receipt)
        assert not options.build.exists()

    monkeypatch.setattr(runner.subprocess, "run", build_command)
    states = iter([inventory({}), inventory({receipt["local_tag"]: IDENT}, 10 if reserve_ok else 9)])
    monkeypatch.setattr(inv, "snapshot", lambda: next(states))
    output = runner.run(root, options)
    assert len(seen) == 1 and output["built"] and output["verified"]
    assert output["decision"] == ("built" if reserve_ok else "hold")
    assert output["blockers"] == ([] if reserve_ok else ["post-build-capacity"])
    if reserve_ok:
        assert runner.pinned(options.build, output["receipt_sha256"]) == receipt
        prior = options.build.read_bytes()
        options.existing = str(options.build), output["receipt_sha256"]
        options.build = None
        options.limits = write(root / "lower-limits", dict.fromkeys(LIMITS, 0))
        monkeypatch.setattr(inv, "snapshot", lambda: inventory({receipt["local_tag"]: IDENT}))
        reused = runner.run(root, options)
        assert reused["decision"] == "reuse" and reused["receipt_sha256"] == output["receipt_sha256"]
        assert Path(options.existing[0]).read_bytes() == prior and len(seen) == 1


@pytest.mark.parametrize(("other_before", "other_after", "used", "expected"), [
    (False, True, 10, ["concurrent-image-change"]),
    (True, False, 10, ["concurrent-image-change"]),
    (True, True, 21, ["post-build-capacity"]),
    (True, True, 20, []),
])
def test_engine_counts_include_untagged_and_free_space_delta_even_above_reserve(
        request_case, monkeypatch, other_before, other_after, used, expected):
    root, options, receipt, _ = request_case
    options.build = root / "result"
    before = dict(inventory({}, free=100), engine_ids=[OTHER] if other_before else [])
    after = dict(inventory({receipt["local_tag"]: IDENT}, free=100 - used),
                 engine_ids=[IDENT, OTHER] if other_after else [IDENT])
    states = iter([before, after])
    monkeypatch.setattr(inv, "snapshot", lambda: next(states))
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: write(Path(cmd[cmd.index("--receipt") + 1]), receipt))
    result = runner.run(root, options)
    assert result["built"] and result["decision"] == ("hold" if expected else "built")
    assert result["blockers"] == expected
    saved = runner.pinned(options.build, result["receipt_sha256"])
    assert saved["schema"] == (runner.HELD if expected else receipt["schema"])


def test_concurrent_build_held_even_within_global_limit(request_case, monkeypatch):
    root, options, receipt, _ = request_case
    options.build = root / "result"
    now = inventory({receipt["local_tag"]: IDENT, name(role="web"): OTHER})
    states = iter([inventory({}), now])
    monkeypatch.setattr(inv, "snapshot", lambda: next(states))
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: write(Path(cmd[cmd.index("--receipt") + 1]), receipt))
    result = runner.run(root, options)
    assert result["built"] and result["decision"] == "hold"
    assert result["blockers"] == ["concurrent-tag-change"] and options.build.is_file()


def test_check_never_overwrites_an_existing_output_or_builds_on_failure(request_case, monkeypatch):
    root, options, _, _ = request_case
    monkeypatch.setattr(inv, "snapshot", lambda: inventory({}))
    options.build = root / "new"
    options.build.symlink_to(root / "missing")
    with pytest.raises(ValueError, match="new receipt"):
        runner.run(root, options)
    assert options.build.is_symlink() and not (root / "missing").exists()


def test_native_build_command_propagates_inputs_without_a_mirror(request_case):
    root, options, _, stage = request_case
    options.cache_check = "check"
    options.cold = True
    target = "config/runtime-specs/example/image-build.json"
    command = runner.build_command(root, dict(stage, capability="native"), {"materials": target},
                                   root / "manifest", options)
    assert command[command.index("--native-build") + 1] == target
    assert "--cold" in command and "--cache-check" in command
    assert not any("mirror" in x for x in command)


def test_no_duplicate_json_keys(tmp_path):
    path = tmp_path / "ambiguous"
    raw = b'{"max_ids":3,"max_ids":4}'
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="Duplicate"):
        runner.pinned(path, sha256(raw).hexdigest())
