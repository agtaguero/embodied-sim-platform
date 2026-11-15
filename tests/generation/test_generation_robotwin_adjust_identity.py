from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

import pytest

from local_platform.generation import catalog, native_robotwin_adjust as wrapper
from local_platform.generation.robotwin_shared import expert as native_robotwin
from local_platform.generation.native_robotwin_adjust import assets
from local_platform.generation.provider_registry import registration


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / "source"
    model = {"scale": [.132] * 3, "functional_matrix": [
        [[1., 0., 0., 0.], [0., 0., -1., .923], [0., 1., 0., 0.], [0., 0., 0., 1.]]],
        "unused_but_bound": "alpha"}
    for name in assets.FILES[:2]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(model))
    config = root / assets.FILES[2]
    config.parent.mkdir(parents=True)
    config.write_bytes(b"synthetic test configuration\n")
    monkeypatch.setattr(assets, "CONFIG_SHA256", hashlib.sha256(config.read_bytes()).hexdigest())
    return root


def execution(source):
    return {"source_path": str(source), assets.FIELD: assets.asset_identity(str(source))}


def spec(source, variant="clean"):
    return {"sha256": "frozen-spec-hash", "execution": execution(source), "request": {
        "target_episodes": 1, "max_candidates": 3, "max_wall_seconds": 120, "max_bytes": 1000000,
        "seed": 5242, "split": "TRAIN"}, "recipe": {
        "id": f"robotwin.adjust_bottle.{variant}.script.v1", "task_id": "adjust_bottle",
        "benchmark_id": "robotwin", "provider": wrapper.PROVIDER, "release": "1.1.0",
        "backend_id": "sapien", "robot_id": "aloha-agilex", "method": "SCRIPT_PLANNER",
        "control_mode": "native_dense_joint_position_velocity", "robotwin_task_config": variant,
        "sampling_preset": variant}}


def mutate_model(path):
    before = path.stat()
    path.write_bytes(path.read_bytes().replace(b"alpha", b"bravo"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns


def test_complete_bytes_and_fixed_file_set(source):
    value = assets.asset_identity(source)
    assert set(value["files"]) == set(assets.FILES)
    assert value["sha256"] == assets._digest({k: v for k, v in value.items() if k != "sha256"})
    for name, record in value["files"].items():
        raw = (source / name).read_bytes()
        assert record == {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


@pytest.mark.parametrize("name", assets.FILES[:2])
def test_same_size_restored_mtime_edit_is_freshly_rejected(source, name):
    frozen = execution(source)
    mutate_model(source / name)
    assert assets.asset_identity(source) != frozen[assets.FIELD]
    with pytest.raises(ValueError, match="differ from frozen"):
        assets.verify_assets(frozen)


@pytest.mark.parametrize("payload", [b"# comment\n", b"gripper_scale: [0, 1]\n", b"x: &ref [1]\ny: *ref\n",
                                      b"!!python/object:evil {}", b"x: 1\nx: 2\n"])
def test_any_unreviewed_config_bytes_are_rejected(source, payload):
    frozen = execution(source)
    (source / assets.FILES[2]).write_bytes(payload)
    with pytest.raises(ValueError, match="Unreviewed"):
        assets.verify_assets(frozen)


def test_same_length_config_comment_edit_with_restored_mtime_is_rejected(source, monkeypatch):
    path = source / assets.FILES[2]
    path.write_bytes(b"# reviewed config\n")
    monkeypatch.setattr(assets, "CONFIG_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    frozen = execution(source)
    before = path.stat()
    path.write_bytes(b"# modified config\n")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns
    with pytest.raises(ValueError, match="Unreviewed"):
        assets.verify_assets(frozen)


@pytest.mark.parametrize("payload", [b'{"scale": [], "scale": [1,1,1]}', b'{"x":NaN}',
                                      b'{"x":Infinity}', b'[]', b'\xff', b'{'])
def test_invalid_json_is_rejected(source, payload):
    (source / assets.FILES[0]).write_bytes(payload)
    with pytest.raises(ValueError):
        assets.asset_identity(source)


@pytest.mark.parametrize("change", [
    lambda v: v.update(scale=[0, .132, .132]),
    lambda v: v.update(scale=[True, .132, .132]),
    lambda v: v.update(scale=[10**400, .132, .132]),
    lambda v: v["functional_matrix"][0][0].__setitem__(0, 10**400),
    lambda v: v.update(functional_matrix=[]),
    lambda v: v["functional_matrix"][0][0].__setitem__(3, .01),
    lambda v: v["functional_matrix"][0][2].__setitem__(3, .01),
    lambda v: v["functional_matrix"][0][3].__setitem__(3, 0),
    lambda v: v["functional_matrix"][0].__setitem__(1, [1, 2]),
])
def test_unsupported_functional_point_semantics_are_rejected(source, change):
    path = source / assets.FILES[0]
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        assets.asset_identity(source)


@pytest.mark.parametrize("name", assets.FILES)
@pytest.mark.parametrize("kind", ["missing", "symlink", "directory", "fifo", "oversized"])
def test_nonregular_and_unbounded_files_fail_closed(source, kind, name):
    path = source / name
    path.unlink()
    if kind == "symlink":
        path.symlink_to(source / assets.FILES[1 if name == assets.FILES[0] else 0])
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "oversized":
        path.write_bytes(b" " * (assets.MAX_FILE_BYTES + 1))
    with pytest.raises((ValueError, OSError)):
        assets.asset_identity(source)


def test_ancestor_symlinks_and_traversal_are_rejected(source):
    link = source.parent / "linked-source"
    link.symlink_to(source, target_is_directory=True)
    with pytest.raises(OSError):
        assets.asset_identity(link)
    with pytest.raises(ValueError):
        assets.asset_identity(str(source) + "/../source")
    actual = source / "assets/objects"
    moved = source / "assets/objects-real"
    actual.rename(moved)
    actual.symlink_to(moved, target_is_directory=True)
    with pytest.raises(OSError):
        assets.asset_identity(source)


def test_read_detects_in_place_change(source, monkeypatch):
    original = os.read
    changed = False
    def read_and_modify(fd, size):
        nonlocal changed
        data = original(fd, size)
        if data and not changed:
            changed = True
            mutate_model(source / assets.FILES[0])
        return data
    monkeypatch.setattr(assets.os, "read", read_and_modify)
    with pytest.raises(ValueError, match="changed during fresh read"):
        assets.asset_identity(source)


@pytest.mark.parametrize("variant", ["clean", "randomized"])
def test_wrapper_preserves_spec_events_and_immutable_episode(source, monkeypatch, tmp_path, variant):
    frozen = spec(source, variant)
    before = deepcopy(frozen)
    episode = tmp_path / "immutable-episode.json"
    episode.write_text('{"provider":"robotwin_expert","generation_spec_sha256":"frozen-spec-hash"}')
    raw = episode.read_bytes()
    candidates = [{"candidate_id": "candidate-000000", "status": "accepted"}]
    expected = {"candidates": candidates, "stopped_reason": "target_reached", "accepted_episodes": 1}
    events = []
    def delegate(actual, output, emit):
        assert actual is frozen and output == tmp_path
        emit("progress", candidate_id="candidate-000000", seed=5242)
        emit("candidate", **candidates[0])
        return expected
    monkeypatch.setattr(native_robotwin, "generate", delegate)
    result = wrapper.generate(frozen, tmp_path, lambda name, **kw: events.append((name, kw)))
    assert frozen == before and episode.read_bytes() == raw
    assert result["candidates"] is candidates and expected == {k: result[k] for k in expected}
    assert result["execution_provider"] == wrapper.PROVIDER
    assert result["semantic_asset_verification"]["checks"] == dict.fromkeys(
        ("before_delegate", "before_candidate", "after_candidate", "after_delegate"), 1)
    assert events == [("progress", {"candidate_id": "candidate-000000", "seed": 5242}),
                      ("candidate", candidates[0])]


@pytest.mark.parametrize("key,value", [("provider", "robotwin_expert"), ("task_id", "shake_bottle"),
    ("id", "robotwin.shake_bottle.clean.script.v1"), ("sampling_preset", "other"),
    ("robotwin_task_config", "randomized"), ("release", "1.0.0"), ("robot_id", "panda"),
    ("control_mode", "joint_position"), ("method", "DEMO_AUGMENT"), ("backend_id", "mujoco")])
def test_unregistered_recipe_never_calls_native(source, monkeypatch, tmp_path, key, value):
    frozen = spec(source)
    frozen["recipe"][key] = value
    monkeypatch.setattr(native_robotwin, "generate", lambda *a: pytest.fail("native was called"))
    with pytest.raises(ValueError, match="Unregistered"):
        wrapper.generate(frozen, tmp_path, lambda *a, **kw: None)


@pytest.mark.parametrize("stage", ["before", "progress", "candidate", "final"])
def test_each_boundary_failure_propagates(source, monkeypatch, tmp_path, stage):
    frozen = spec(source)
    events = []
    path = source / assets.FILES[1]
    if stage == "before":
        mutate_model(path)
    def delegate(actual, output, emit):
        assert stage != "before", "native invoked before frozen asset verification"
        for event in ("progress", "candidate"):
            if stage == event:
                mutate_model(path)
            emit(event, candidate_id="candidate-000000")
        if stage == "final":
            mutate_model(path)
        return {"candidates": [{}]}
    monkeypatch.setattr(native_robotwin, "generate", delegate)
    with pytest.raises(ValueError, match="differ from frozen"):
        wrapper.generate(frozen, tmp_path, lambda event, **kw: events.append(event))
    assert len(events) == {"before": 0, "progress": 0, "candidate": 1, "final": 2}[stage]


def test_swallowed_boundary_failure_stays_fatal_after_restore(source, monkeypatch, tmp_path):
    frozen = spec(source)
    path = source / assets.FILES[0]
    original = path.read_bytes()
    def delegate(actual, output, emit):
        mutate_model(path)
        try:
            emit("progress", candidate_id="candidate-000000")
        except ValueError:
            pass
        path.write_bytes(original)
        return {"candidates": []}
    monkeypatch.setattr(native_robotwin, "generate", delegate)
    with pytest.raises(ValueError, match="differ from frozen"):
        wrapper.generate(frozen, tmp_path, lambda *a, **kw: None)


@pytest.mark.parametrize("change", [lambda x: x.pop(assets.FIELD),
    lambda x: x[assets.FIELD].update(source_path="/different/source"),
    lambda x: x[assets.FIELD].update(sha256="0" * 64)])
def test_missing_or_modified_binding_never_calls_native(source, monkeypatch, tmp_path, change):
    frozen = spec(source)
    change(frozen["execution"])
    monkeypatch.setattr(native_robotwin, "generate", lambda *a: pytest.fail("native was called"))
    with pytest.raises(ValueError):
        wrapper.generate(frozen, tmp_path, lambda *a, **kw: None)


def test_missing_candidate_boundary_is_fatal(source, monkeypatch, tmp_path):
    monkeypatch.setattr(native_robotwin, "generate", lambda *a: {"candidates": [{}]})
    with pytest.raises(ValueError, match="boundaries"):
        wrapper.generate(spec(source), tmp_path, lambda *a, **kw: None)


def setup_catalog(monkeypatch, source):
    # These fixtures isolate the bottle semantic contract. Complete-tree
    # admission and mutation revocation are covered in test_robotwin_generation_assets.
    from local_platform.generation import robotwin_generation_assets
    monkeypatch.setattr(robotwin_generation_assets, "asset_identity", lambda *a: {"fixture": "complete-tree"})
    from local_platform.runners import robotwin
    monkeypatch.setattr(catalog, "_runtime", lambda *a: {"source_path": str(source), "available": True, "reason": ""})
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    monkeypatch.setattr(robotwin, "source_identity", lambda *a: {"assets": {"revision": "test"}})
    monkeypatch.setattr(robotwin, "asset_reason", lambda *a: "")


def test_catalog_reads_only_selected_semantic_assets(source, monkeypatch):
    setup_catalog(monkeypatch, source)
    monkeypatch.setattr(assets, "asset_identity", lambda *a: pytest.fail("unrelated recipe read adjust assets"))
    selected = catalog.get_catalog(recipe_ids={"robotwin.shake_bottle.clean.script.v1"})["items"]
    assert len(selected) == 1 and selected[0]["provider"] == "robotwin_expert"


def test_catalog_stale_evidence_and_changed_bytes_cannot_open_gate(source, monkeypatch):
    setup_catalog(monkeypatch, source)
    ids = {f"robotwin.adjust_bottle.{v}.script.v1" for v in ("clean", "randomized")}
    first = catalog.get_catalog(recipe_ids=ids)["items"]
    evidence = {item["id"]: {"status": "passed", "identity_sha256": "old-small-identity", "accepted_episodes": 2}
                for item in first}
    monkeypatch.setattr(catalog, "_evidence", lambda: evidence)
    assert all(not item["available"] for item in catalog.get_catalog(recipe_ids=ids)["items"])
    for item in first:
        evidence[item["id"]]["identity_sha256"] = item["identity_sha256"]
    assert all(item["available"] for item in catalog.get_catalog(recipe_ids=ids)["items"])
    mutate_model(source / assets.FILES[0])
    changed = catalog.get_catalog(recipe_ids=ids)["items"]
    assert all(not item["available"] and item["validation_evidence"] is None for item in changed)
    assert all(item["execution"][assets.FIELD] != first[0]["execution"][assets.FIELD] for item in changed)
    assert all(item["provider"] == wrapper.PROVIDER and item["release"] == "1.1.0" for item in changed)


def test_missing_assets_block_only_two_selected_recipes(source, monkeypatch):
    setup_catalog(monkeypatch, source)
    ids = {"robotwin.adjust_bottle.clean.script.v1", "robotwin.shake_bottle.clean.script.v1"}
    first = {x["id"]: x for x in catalog.get_catalog(recipe_ids=ids)["items"]}
    monkeypatch.setattr(catalog, "_evidence", lambda: {k: {
        "status": "passed", "identity_sha256": v["identity_sha256"], "accepted_episodes": 20}
        for k, v in first.items()})
    (source / assets.FILES[0]).unlink()
    result = {x["id"]: x for x in catalog.get_catalog(recipe_ids=ids)["items"]}
    assert not result["robotwin.adjust_bottle.clean.script.v1"]["available"]
    assert "语义资产" in result["robotwin.adjust_bottle.clean.script.v1"]["reason"]
    assert result["robotwin.shake_bottle.clean.script.v1"]["available"]


def test_extreme_json_number_does_not_abort_catalog(source, monkeypatch):
    setup_catalog(monkeypatch, source)
    path = source / assets.FILES[0]
    value = json.loads(path.read_text())
    value["scale"][0] = 10**400
    path.write_text(json.dumps(value))
    items = catalog.get_catalog(recipe_ids={"robotwin.adjust_bottle.clean.script.v1",
                                          "robotwin.shake_bottle.clean.script.v1"})["items"]
    assert len(items) == 2
    selected = next(x for x in items if x["provider"] == wrapper.PROVIDER)
    assert not selected["available"] and "Non-finite" in selected["reason"]


def test_registration_includes_delegate_semantics_and_guards():
    value = registration(wrapper.PROVIDER)
    assert value["module"] == "native_robotwin_adjust"
    assert {"local_platform/generation/robotwin_shared/expert.py", "local_platform/generation/native.py",
            "local_platform/runners/robotwin.py"} <= set(value["sources"])
    assert Path(assets.__file__).parent == Path(wrapper.__file__).parent
