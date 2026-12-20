"""Bound new workstation builds. All commands and images in the tests are synthetic."""

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from scripts.dev import build_staged_image as runner, local_build_inventory as inv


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
    row = data["objects"][IDENT]
    assert row["expected_metadata"] and row["container"] and row["other_aliases"] == 1
    assert row["tags"] == [cold, warm] and "other:stable" not in json.dumps(data)
    assert seen.count(("image", "ls")) == 2


@pytest.mark.parametrize("change", ["tags", "containers"])
def test_moving_inventory_does_not_yield_a_plan(monkeypatch, change):
    monkeypatch.setattr(inv.offline_docker, "require_local_engine", lambda: None)
    monkeypatch.setattr(inv, "docker", lambda *args: ["/"])
    tags = iter([{}, {name(): IDENT} if change == "tags" else {}])
    containers = iter([set(), {IDENT}])
    monkeypatch.setattr(inv, "_tags", lambda: next(tags))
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


@pytest.mark.parametrize("reserve_ok", [True, False])
def test_single_serialized_offline_command_and_capacity_readback(request_case, monkeypatch, reserve_ok):
    root, options, receipt, _ = request_case
    options.build = root / "new"
    seen = []

    def build_command(command, **kwargs):
        seen.append(command)
        assert "--offline" in command and "--cache-check" not in command
        assert command[command.index("--local-bases") + 2] == "f" * 64
        assert command[command.index("--python-image") + 1] == BASE["PYTHON_IMAGE"]
        assert kwargs["check"]
        write(options.build, receipt)

    monkeypatch.setattr(runner.subprocess, "run", build_command)
    states = iter([inventory({}), inventory({receipt["local_tag"]: IDENT}, 10 if reserve_ok else 9)])
    monkeypatch.setattr(inv, "snapshot", lambda: next(states))
    output = runner.run(root, options)
    assert len(seen) == 1 and output["built"] and output["verified"]
    assert output["decision"] == ("built" if reserve_ok else "hold")
    assert output["blockers"] == ([] if reserve_ok else ["post-build-capacity"])


def test_concurrent_build_held_even_within_global_limit(request_case, monkeypatch):
    root, options, receipt, _ = request_case
    options.build = root / "result"
    now = inventory({receipt["local_tag"]: IDENT, name(role="web"): OTHER})
    states = iter([inventory({}), now])
    monkeypatch.setattr(inv, "snapshot", lambda: next(states))
    monkeypatch.setattr(runner.subprocess, "run", lambda *args, **kwargs: write(options.build, receipt))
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
