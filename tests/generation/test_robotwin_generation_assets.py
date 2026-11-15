from copy import deepcopy
import hashlib
import os

import pytest
import yaml

from local_platform.generation import robotwin_generation_assets as assets


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    robot = root / assets.ROBOT
    files = {
        "urdf/robot.urdf": '<robot name="r"><link name="base"><inertial><mass value="1.0"/></inertial>'
                           '<visual><geometry><mesh filename="../meshes/robot.stl"/></geometry></visual></link></robot>',
        "meshes/robot.stl": "fixture-mesh-alpha",
        "robot.srdf": '<robot name="r"/>',
        "left.yml": "spheres: []\n",
        "right.yml": "spheres: []\n",
    }
    for name, value in files.items():
        path = robot / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    (robot / "config.yml").write_text(yaml.safe_dump({"urdf_path": "urdf/robot.urdf", "srdf_path": "robot.srdf"}))
    for arm in ("left", "right"):
        (robot / f"curobo_{arm}.yml").write_text(yaml.safe_dump({"robot_cfg": {"kinematics": {
            "urdf_path": str(robot / "urdf/robot.urdf"), "asset_root_path": None,
            "use_usd_kinematics": False, "collision_spheres": str(robot / f"{arm}.yml")}}}))
    objects = root / "assets/objects/bottle"
    objects.mkdir(parents=True)
    (objects / "model.obj").write_text("mtllib model.mtl\nv 0 0 0\n")
    (objects / "model.mtl").write_text("newmtl material\nmap_Kd texture.png\n")
    (objects / "texture.png").write_bytes(b"fixture-image-alpha")
    (objects / "model_data.json").write_text('{"mass":1.0}')
    background = root / "assets/background_texture/seen"
    background.mkdir(parents=True)
    (background / "0.png").write_bytes(b"fixture-background-alpha")
    return root


def spec(source, variant="randomized"):
    return {"execution": {"source_path": str(source), assets.FIELD: assets.asset_identity(source, variant)},
            "recipe": {"robotwin_task_config": variant, "robot_id": "aloha-agilex"}}


def mutate(path):
    before = path.stat()
    raw = path.read_bytes()
    changed = raw.replace(b"alpha", b"bravo").replace(b'"1.0"', b'"2.0"').replace(b'":1.0', b'":2.0')
    assert raw != changed and len(raw) == len(changed)
    path.write_bytes(changed)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns


def test_compact_identity_reads_all_file_bytes(source):
    value = assets.asset_identity(source, "randomized")
    selected = [p for p in source.rglob("*") if p.is_file()]
    files = {p.relative_to(source).as_posix(): {"bytes": p.stat().st_size,
             "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in selected}
    assert value["file_count"] == len(files)
    assert value["size_bytes"] == sum(r["bytes"] for r in files.values())
    assert value["files_sha256"] == assets._digest(files)
    assert value["optional_textures_present"] is False
    assert "files" not in value  # Frozen plans do not repeat thousands of rows.
    assert assets.asset_identity(source, "randomized") == value


@pytest.mark.parametrize("relative", [
    assets.ROBOT + "/urdf/robot.urdf", assets.ROBOT + "/meshes/robot.stl",
    "assets/objects/bottle/texture.png", "assets/objects/bottle/model_data.json",
    "assets/background_texture/seen/0.png",
])
def test_content_mutation_with_same_size_and_mtime_changes_identity(source, relative):
    frozen = spec(source)
    mutate(source / relative)
    assert assets.asset_identity(source, "randomized") != frozen["execution"][assets.FIELD]
    called = []
    with pytest.raises(ValueError, match="differ from frozen"):
        assets.guarded_generate(frozen, None, lambda *a, **k: None, lambda *a: called.append(True))
    assert not called


def test_clean_configuration_excludes_unused_random_background(source):
    before = assets.asset_identity(source, "clean")
    mutate(source / "assets/background_texture/seen/0.png")
    assert assets.asset_identity(source, "clean") == before
    assert assets.asset_identity(source, "randomized")["file_count"] == before["file_count"] + 1


def test_new_optional_texture_tree_and_new_files_change_identity(source):
    before = assets.asset_identity(source, "clean")
    texture = source / "assets/textures/new.png"
    texture.parent.mkdir()
    texture.write_bytes(b"new")
    after = assets.asset_identity(source, "clean")
    assert after != before and after["optional_textures_present"]
    (source / "assets/objects/new.json").write_text("{}")
    assert assets.asset_identity(source, "clean") != after


@pytest.mark.parametrize("kind", ["file_link", "tree_link", "fifo", "missing_robot", "empty"])
def test_missing_nonregular_and_linked_assets_fail_closed(source, tmp_path, kind):
    path = source / "assets/objects/bottle/texture.png"
    if kind == "tree_link":
        root = source / "assets/objects"
        root.rename(source / "assets/saved")
        root.symlink_to(source / "assets/saved", target_is_directory=True)
    elif kind == "empty":
        path = source / "assets/background_texture/seen/0.png"
        path.unlink()
    elif kind == "missing_robot":
        (source / assets.ROBOT / "meshes/robot.stl").unlink()
    else:
        path.unlink()
        if kind == "file_link":
            other = tmp_path / "outside.png"
            other.write_bytes(b"outside")
            path.symlink_to(other)
        elif kind == "fifo":
            os.mkfifo(path)
    with pytest.raises((ValueError, OSError)):
        assets.asset_identity(source, "randomized")


def test_mesh_reference_to_unbound_file_is_rejected(source):
    outside = source / "assets/unbound.png"
    outside.write_bytes(b"outside frozen trees")
    (source / "assets/objects/bottle/model.mtl").write_text("newmtl material\nmap_Kd ../../unbound.png\n")
    with pytest.raises(ValueError, match="escapes"):
        assets.asset_identity(source, "randomized")


def test_missing_packaged_model_reference_is_bound_as_absence(source):
    path = source / "assets/objects/bottle/texture.png"
    raw = path.read_bytes()
    complete = assets.asset_identity(source, "randomized")
    path.unlink()
    incomplete = assets.asset_identity(source, "randomized")
    assert incomplete != complete and incomplete["missing_packaged_references"] == 1
    assert assets.asset_identity(source, "randomized") == incomplete
    path.write_bytes(raw)
    assert assets.asset_identity(source, "randomized") == complete


def test_obj_material_edges_preserve_quotes_and_multiple_libraries(source):
    directory = source / "assets/objects/bottle"
    (directory / "another material.mtl").write_text("newmtl second\nmap_Kd missing.png\n")
    (directory / "model.obj").write_text('v 0 0 0\n  mtllib model.mtl "another material.mtl" # comment\n')
    value = assets.asset_identity(source, "randomized")
    assert value["missing_packaged_references"] == 1
    (directory / "another material.mtl").write_text("map_Kd ../../../../escaped.png\n")
    with pytest.raises(ValueError, match="escapes"):
        assets.asset_identity(source, "randomized")


def test_collada_streams_geometry_and_keeps_only_image_resources(source, monkeypatch):
    directory = source / "assets/objects/bottle"
    path = directory / "model.dae"
    path.write_text('<COLLADA xmlns="urn:collada"><library_geometries><float_array>' +
                    '0 1 2 ' * 10000 + '</float_array></library_geometries><library_images>'
                    '<image><init_from>texture.png</init_from></image>'
                    '<image><init_from><ref>missing.png</ref></init_from></image></library_images>'
                    '<surface><init_from>local-image-id</init_from></surface></COLLADA>')
    monkeypatch.setattr(assets, "TEXT_BUDGET", 100)
    assert list(assets._mesh_edges(path)) == [("texture.png", False), ("missing.png", False)]
    path.write_text('<COLLADA><image><init_from>' + 'x' * 101 + '</init_from></image></COLLADA>')
    with pytest.raises(ValueError, match="URI exceeds"):
        list(assets._mesh_edges(path))


def test_missing_internal_edge_does_not_hide_later_external_reference(source):
    (source / "assets/objects/bottle/model.mtl").write_text(
        "newmtl material\nmap_Kd missing.png\nmap_Ks ../../../../escape.png\n")
    with pytest.raises(ValueError, match="escapes"):
        assets.asset_identity(source, "randomized")


@pytest.mark.parametrize("change", ["external_urdf", "external_spheres", "usd", "asset_root", "duplicate", "xml"])
def test_unbound_or_malformed_native_configuration_is_rejected(source, tmp_path, change):
    robot = source / assets.ROBOT
    path = robot / "curobo_left.yml"
    data = yaml.safe_load(path.read_text())
    kin = data["robot_cfg"]["kinematics"]
    if change.startswith("external"):
        external = tmp_path / "external.urdf"
        external.write_text('<robot name="external"/>')
        kin["urdf_path" if change == "external_urdf" else "collision_spheres"] = str(external)
    elif change == "usd":
        kin["use_usd_kinematics"] = True
    elif change == "asset_root":
        kin["asset_root_path"] = str(tmp_path)
    elif change == "xml":
        (robot / "urdf/robot.urdf").write_text("<broken")
    if change == "duplicate":
        path.write_text("robot_cfg: {}\nrobot_cfg: {}\n")
    else:
        path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError):
        assets.asset_identity(source, "randomized")


def test_change_during_hashing_is_rejected_even_when_bytes_are_restored(source, monkeypatch):
    original = assets._hash_file
    changed = False
    def racing(path, expected):
        nonlocal changed
        result = original(path, expected)
        if not changed:
            changed = True
            raw = path.read_bytes()
            path.write_bytes(raw)
            os.utime(path, ns=(path.stat().st_atime_ns, expected[4]))
        return result
    monkeypatch.setattr(assets, "_hash_file", racing)
    with pytest.raises(ValueError, match="changed during identity"):
        assets.asset_identity(source, "randomized")


def test_normal_guard_preserves_reports_and_emits(source):
    frozen = spec(source)
    events = []
    candidate = {"status": "accepted", "candidate_id": "candidate-000000"}
    def delegate(specification, output, emit):
        assert specification is frozen
        emit("progress", index=0)
        emit("candidate", **candidate)
        return {"candidates": [candidate], "stopped_reason": "target_reached"}
    result = assets.guarded_generate(frozen, None, lambda event, **payload: events.append((event, payload)), delegate)
    assert result["candidates"] == [candidate]
    assert [event for event, _ in events] == ["progress", "candidate"]
    assert result["robotwin_asset_verification"]["binding"] == frozen["execution"][assets.FIELD]
    assert result["robotwin_asset_verification"]["checks"] == {
        "before_candidate": 1, "after_candidate": 1, "after_delegate": 1}


@pytest.mark.parametrize("when", ["before_candidate", "during_candidate", "after_candidate"])
def test_guard_rejects_inflight_mutation(source, when):
    frozen = spec(source)
    events = []
    def delegate(specification, output, emit):
        if when == "before_candidate": mutate(source / "assets/objects/bottle/texture.png")
        emit("progress", index=0)
        if when == "during_candidate": mutate(source / "assets/objects/bottle/texture.png")
        emit("candidate", status="accepted")
        if when == "after_candidate": mutate(source / "assets/objects/bottle/texture.png")
        return {"candidates": [{"status": "accepted"}]}
    with pytest.raises(ValueError, match="changed during generation"):
        assets.guarded_generate(frozen, None, lambda event, **payload: events.append(event), delegate)
    if when != "after_candidate": assert "candidate" not in events


def test_delegate_cannot_swallow_guard_failure(source):
    frozen = spec(source)
    path = source / "assets/objects/bottle/texture.png"
    raw = path.read_bytes()
    def delegate(specification, output, emit):
        emit("progress")
        mutate(path)
        try: emit("candidate", status="accepted")
        except ValueError: pass
        path.write_bytes(raw)
        return {"candidates": []}
    with pytest.raises(ValueError, match="changed during generation"):
        assets.guarded_generate(frozen, None, lambda *a, **k: None, delegate)


def test_transient_optional_texture_tree_is_detected(source):
    frozen = spec(source)
    def delegate(specification, output, emit):
        emit("progress")
        directory = source / "assets/textures"
        directory.mkdir()
        texture = directory / "temporary.png"
        texture.write_bytes(b"transient runtime input")
        texture.unlink()
        directory.rmdir()
        emit("candidate", status="accepted")
        return {"candidates": [{"status": "accepted"}]}
    with pytest.raises(ValueError, match="changed during generation"):
        assets.guarded_generate(frozen, None, lambda *a, **k: None, delegate)


def test_delegate_must_emit_candidate_boundaries(source):
    with pytest.raises(ValueError, match="omitted guarded"):
        assets.guarded_generate(spec(source), None, lambda *a, **k: None,
                               lambda *a: {"candidates": [{"status": "accepted"}]})


@pytest.mark.parametrize("variant,robot", [("unknown", "aloha-agilex"), ("clean", "panda")])
def test_unregistered_variant_and_robot_are_rejected(source, variant, robot):
    with pytest.raises(ValueError, match="Unsupported"):
        assets.asset_identity(source, variant, robot)


def test_absent_frozen_binding_cannot_enter_simulator(source, monkeypatch):
    frozen = deepcopy(spec(source))
    del frozen["execution"][assets.FIELD]
    monkeypatch.setattr(assets, "_read", lambda *a: pytest.fail("read assets for an unfrozen plan"))
    with pytest.raises(ValueError, match="differ from frozen"):
        assets.guarded_generate(frozen, None, lambda *a, **k: None, lambda *a: pytest.fail("entered simulator"))


def test_catalog_revokes_admission_after_same_stat_asset_change(source, monkeypatch):
    from local_platform.generation import catalog
    from local_platform.runners import robotwin
    monkeypatch.setattr(catalog, "_runtime", lambda *a: {
        "source_path": str(source), "available": True, "reason": "", "python": "/fixture/python"})
    monkeypatch.setattr(robotwin, "source_identity", lambda *a: {"assets": {"revision": "fixed"}})
    monkeypatch.setattr(robotwin, "asset_reason", lambda *a: "")
    evidence = {}
    monkeypatch.setattr(catalog, "_evidence", lambda: evidence)
    ids = ["robotwin.stack_blocks_two.clean.script.v1", "robotwin.stack_blocks_three.clean.script.v1"]
    reads = []
    original = assets.asset_identity
    def counted(*args):
        reads.append(args)
        return original(*args)
    monkeypatch.setattr(assets, "asset_identity", counted)
    before = catalog.get_catalog(recipe_ids=ids)["items"]
    assert len(before) == 2 and len(reads) == 1
    assert all(row["dependencies_ready"] for row in before)
    for row in before:
        evidence[row["id"]] = {"status": "passed", "identity_sha256": row["identity_sha256"], "accepted_episodes": 1}
    assert all(row["available"] for row in catalog.get_catalog(recipe_ids=ids)["items"])
    assert len(reads) == 2  # Request-local sharing does not cache later admission.
    mutate(source / assets.ROBOT / "urdf/robot.urdf")
    after = catalog.get_catalog(recipe_ids=ids)["items"]
    assert len(reads) == 3
    assert all(not row["available"] and row["dependencies_ready"] for row in after)
    assert all(old["identity_sha256"] != new["identity_sha256"] for old, new in zip(before, after))
    (source / assets.ROBOT / "meshes/robot.stl").unlink()
    blocked = catalog.get_catalog(recipe_ids=ids)["items"]
    assert len(reads) == 4  # A shared broken tree is not scanned once per task.
    assert all(not row["dependencies_ready"] and "资产内容不可用" in row["reason"] for row in blocked)


@pytest.mark.parametrize("provider", ["robotwin_expert", "robotwin_semantic_roles_expert", "robotwin_adjust_bottle_expert"])
def test_public_provider_entry_enforces_byte_binding(source, monkeypatch, provider):
    from local_platform.generation import native_robotwin, native_robotwin_semantic, native_robotwin_adjust
    module = {"robotwin_expert": native_robotwin, "robotwin_semantic_roles_expert": native_robotwin_semantic,
              "robotwin_adjust_bottle_expert": native_robotwin_adjust}[provider]
    frozen = spec(source)
    task = "place_container_plate" if module is native_robotwin_semantic else "adjust_bottle"
    frozen["recipe"].update(id=f"robotwin.{task}.randomized.script.v1", task_id=task, provider=provider,
                            benchmark_id="robotwin", backend_id="sapien", release="1.1.0",
                            sampling_preset="randomized", method="SCRIPT_PLANNER",
                            control_mode="native_dense_joint_position_velocity")
    entered = []
    def delegate(specification, output, emit):
        entered.append(True)
        emit("progress")
        emit("candidate", status="accepted")
        return {"candidates": [{"status": "accepted"}]}
    from local_platform.generation.robotwin_shared import expert
    monkeypatch.setattr(expert if module in (native_robotwin, native_robotwin_adjust) else module, "_generate", delegate)
    if module is native_robotwin_adjust:
        # This test exercises the shared complete tree guard; the narrow bottle
        # semantic contract has its own tests with reviewed object metadata.
        monkeypatch.setattr(module, "verify_assets", lambda *a: {"fixture": "semantic"})
    result = module.generate(frozen, None, lambda *a, **k: None)
    assert result["robotwin_asset_verification"]["checks"]["after_candidate"] == 1
    assert len(entered) == 1
    mutate(source / "assets/objects/bottle/texture.png")
    with pytest.raises(ValueError, match="differ from frozen"):
        module.generate(frozen, None, lambda *a, **k: None)
    assert len(entered) == 1


@pytest.mark.parametrize("provider", ["robotwin_expert", "robotwin_semantic_roles_expert", "robotwin_adjust_bottle_expert"])
def test_provider_identity_covers_asset_verifier_and_parser(tmp_path, provider):
    import shutil
    from local_platform.generation import provider_registry
    root = provider_registry.ROOT
    registration = provider_registry.registration(provider)
    module_source = provider_registry._module_source(registration["module"], root)
    names = [*provider_registry.COMMON_SOURCES, *registration["sources"],
             *(str(path.relative_to(root)) for path in provider_registry._files(module_source)),
             f"local_platform/generation/providers/{provider}.json"]
    for name in names:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, destination)
    before = provider_registry.code_identity(provider, tmp_path)
    for name in ("local_platform/generation/robotwin_generation_assets.py", "local_platform/generation/source_replay_assets.py"):
        path = tmp_path / name
        original = path.read_bytes()
        path.write_bytes(original + b"\n# changed binding implementation\n")
        assert provider_registry.code_identity(provider, tmp_path) != before
        path.write_bytes(original)
