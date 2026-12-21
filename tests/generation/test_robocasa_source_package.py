from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from local_platform.generation import robocasa_source_package as package
from local_platform.cluster_execution.artifact_store import robocasa_inputs, source_layout
from local_platform.native.content import digest
from local_platform import robocasa_assets
from local_platform.generation import robocasa_mimicgen_tasks_runtime as runtime
from local_platform.generation.robocasa_shared.prepared_input import prepared_input


def miniature_source(tmp_path, monkeypatch):
    original = tmp_path / "original"
    source_id = "registered-drawer"
    binding = "robocasa-mimicgen/OpenFridgeDrawer"
    preparation = ".local-data/generation-inputs/robocasa-mimicgen-tasks/" + source_id + "/approved"
    task = {"input_provenance": preparation + "/input/provenance.json",
            "prepared": {"path": preparation + "/prepared.hdf5"}}
    source = {"id": source_id, "task_id": "OpenFridgeDrawer"}
    monkeypatch.setattr(runtime, "task_binding", lambda name: ({"source": source}, task))
    monkeypatch.setattr(source_layout, "registration", lambda name: ({"source": source}, task))
    mounts = package.layout(binding)

    def put(name, raw):
        area, path = name.split("/", 1)
        path = original / mounts[area] / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    index = {"files": [{"path": "meta.json", "size_bytes": 2, "sha256": put("demonstrations/data/meta.json", b"{}")}]}
    source["source_index_sha256"] = digest(index)
    manifest = put("demonstrations/manifest.json", json.dumps({"source": source, "index": index}).encode())
    task["input_sha256"] = put("prepared/input/source.hdf5", b"adapted")
    task["prepared"]["sha256"] = put("prepared/prepared.hdf5", b"prepared")
    task["prepared"]["demo_keys"] = [f"demo_{i}" for i in range(10)]
    provenance = {
        "schema_version": "robocasa-mimicgen-input.v1", "original_published_hdf5": False,
        "source_identity": {"manifest_sha256": manifest, "source": source},
        "source_id": source_id, "task_id": source["task_id"], "sha256": task["input_sha256"], "size_bytes": 7,
        "selection": {"n": 10, "filter_key": None},
        "selected_episodes": [{"hdf5_demo": name, "source_episode": f"episode_{i:06d}"}
                              for i, name in enumerate(task["prepared"]["demo_keys"])],
    }
    task["input_provenance_sha256"] = put("prepared/input/provenance.json", json.dumps(provenance).encode())
    for tree in robocasa_assets.TREES:
        put(tree + "/meshes/model.obj", b"v 1 2 3")
    receipt = robocasa_assets.prepare_manifest(original)
    task["assets_manifest_sha256"] = receipt["manifest_sha256"]
    archive = tmp_path / package.ARCHIVE
    bound = package.prepare(original, binding, archive)
    return original, archive, bound, task


@pytest.fixture
def evaluation_sources(tmp_path, monkeypatch):
    original, current = tmp_path / "registered", tmp_path / "reinstalled"
    layout = source_layout.ROBOCASA_EVALUATION
    definition, _ = source_layout.registration(layout)
    for root in original, current:
        for name, path in robocasa_assets.TREES.items():
            mesh = root / path / "meshes/box.obj"
            mesh.parent.mkdir(parents=True)
            mesh.write_bytes(name.encode())
    receipt = robocasa_assets.prepare_manifest(original)
    fresh = robocasa_assets.prepare_manifest(current)
    assert receipt["content_digest"] == fresh["content_digest"]
    assert receipt["manifest_sha256"] != fresh["manifest_sha256"]
    monkeypatch.setattr(source_layout, "registration",
                        lambda _: (definition, {"assets_manifest_sha256": receipt["manifest_sha256"]}))
    return current, original / robocasa_assets.MANIFEST, layout


def test_evaluation_package_reuses_pinned_original_after_reinstallation(tmp_path, evaluation_sources, monkeypatch):
    from local_platform.robocasa_execution.reference import asset_identity

    current, manifest, layout = evaluation_sources
    fresh = current / robocasa_assets.MANIFEST
    before = fresh.read_bytes()
    old = manifest.read_bytes()
    archive = tmp_path / package.ARCHIVE
    with pytest.raises(ValueError, match="registered SHA256"):
        package.prepare(current, layout, archive)
    bound = package.prepare(current, layout, archive, assets_manifest=manifest)
    assert bound["file_count"] == 3
    stage = tmp_path / "inputs/source"
    stage.parent.mkdir()
    for _ in range(2):
        package.unpack(archive, stage, bound, lambda: None)
    assert (stage / "inventory/assets-manifest.json").read_bytes() == old
    assert fresh.read_bytes() == before and manifest.read_bytes() == old

    runtime_root = tmp_path / "worker"
    for area, path in package.layout(layout).items():
        target = runtime_root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        (stage / area).rename(target)
    registration = runtime_root / "config/runtime-specs/robocasa/assets.json"
    registration.parent.mkdir(parents=True)
    registration.write_text(json.dumps({"schema": "robocasa-installed-assets-binding.v1",
                                        "manifest": robocasa_assets.MANIFEST, "manifest_sha256": sha256(old).hexdigest()}))
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_SOURCE_LAYOUT", layout)
    monkeypatch.delenv("SIM_PLATFORM_FROZEN_MODEL_ROOT", raising=False)
    verified = asset_identity(runtime_root)
    assert verified["assets_verified"] and verified["file_count"] == 2
    (runtime_root / robocasa_assets.TREES["robosuite"] / "meshes/box.obj").write_bytes(b"Xobosuite")
    with pytest.raises(ValueError, match="content SHA256"):
        asset_identity(runtime_root)


@pytest.mark.parametrize("fault", ["substituted", "link", "changed-mesh", "missing-tree", "output-name"])
def test_evaluation_package_never_substitutes_registered_material(tmp_path, evaluation_sources, fault):
    current, manifest, layout = evaluation_sources
    archive = tmp_path / package.ARCHIVE
    if fault == "substituted":
        manifest = current / robocasa_assets.MANIFEST
    elif fault == "link":
        link = tmp_path / "manifest-link"
        link.symlink_to(manifest)
        manifest = link
    elif fault == "changed-mesh":
        (current / robocasa_assets.TREES["robocasa"] / "meshes/box.obj").write_bytes(b"Xobocasa")
    elif fault == "missing-tree":
        (current / robocasa_assets.TREES["robosuite"]).rename(tmp_path / "absent")
    else:
        archive = tmp_path / "other.zip"
    with pytest.raises((ValueError, FileNotFoundError)):
        package.prepare(current, layout, archive, assets_manifest=manifest)
    assert not archive.exists()


def test_evaluation_packager_starts_without_a_simulation_environment():
    import subprocess
    import sys

    process = subprocess.run([sys.executable, "-BS", "-m", package.__name__, "--help"],
                             cwd=source_layout.ROOT, capture_output=True, text=True, check=True)
    assert "--assets-manifest" in process.stdout
    refused = subprocess.run([sys.executable, "-BS", "-m", package.__name__, "--runtime-root", ".",
                              "--task", "OpenDrawer", "--assets-manifest", "unknown", "--output", package.ARCHIVE],
                             cwd=source_layout.ROOT, capture_output=True, text=True)
    assert refused.returncode == 2 and "only available for the evaluation layout" in refused.stderr


def test_pod_mounts_match_the_registered_native_reader():
    name = "robocasa-mimicgen/OpenFridgeDrawer"
    assert source_layout.registration(name) == runtime.task_binding("OpenFridgeDrawer")
    assert source_layout.layout(name) == package.layout(name)
    for invalid in ("unknown/OpenFridgeDrawer", "robocasa-mimicgen/../OpenFridgeDrawer"):
        with pytest.raises(ValueError):
            source_layout.layout(invalid)


@pytest.mark.parametrize(("module", "task"), [
    ("robocasa_mimicgen", "PickPlaceCounterToSink"),
    ("robocasa_mimicgen_drawers", "OpenDrawer"),
    ("robocasa_shared.mimicgen_dynamic", "CloseCabinet"),
    ("robocasa_shared.mimicgen_tasks", "OpenFridgeDrawer"),
])
@pytest.mark.parametrize("other_task", [False, True])
def test_frozen_generation_guards_object_writes_before_starting_candidates(
        tmp_path, monkeypatch, module, task, other_task):
    from importlib import import_module
    from types import SimpleNamespace

    provider = import_module("local_platform.generation." + module)
    prepared = {"path": "demo", "demo_keys": ["demo_0"]}
    spec = {
        "execution": {"runtime_root": str(tmp_path), "mimicgen_prepared": prepared, "mimicgen_runtime": {}},
        "request": {}, "recipe": {"task_id": task},
    }
    api = SimpleNamespace(demo_keys=lambda *a, **kw: ["demo_0"], env_metadata=lambda **kw: {})
    monkeypatch.setattr(provider, "_official_api", lambda: api)
    monkeypatch.setattr(provider, "generation_loop", lambda *a: pytest.fail("Started on unverified assets"))
    options = {}
    if module == "robocasa_shared.mimicgen_dynamic":
        options = dict(verify_execution=lambda spec: None, validate_dynamic_stages=None)
    else:
        monkeypatch.setattr(provider, "verify_execution", lambda spec: None)
    (tmp_path / robocasa_assets.TREES["robocasa"] / "objects").mkdir(parents=True)
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_SOURCE_LAYOUT", "robocasa-mimicgen/" + ("Other" if other_task else task))
    with pytest.raises(ValueError, match="this task's frozen source" if other_task else "read-only mount"):
        provider.generate(spec, tmp_path, None, **options)


@pytest.mark.parametrize("fail", [False, True])
def test_official_replay_scratch_without_mimicgen_layout(tmp_path, monkeypatch, fail):
    from pathlib import Path
    import sys
    from types import SimpleNamespace

    from local_platform.generation.robocasa_shared.replay import replay_object_scratch

    monkeypatch.delenv("SIM_PLATFORM_FROZEN_SOURCE_LAYOUT", raising=False)
    model = tmp_path / robocasa_assets.TREES["robocasa"] / "objects/bowl/model.xml"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"<mujoco/>")
    temporary = []

    class Loader:
        def __init__(self, *, name, mjcf_path):
            link = Path(mjcf_path)
            assert link.samefile(model) and link.parent != model.parent
            scratch = link.with_name("transformed.xml")
            scratch.write_bytes(b"transformed")
            temporary.append(scratch)
            if fail:
                raise RuntimeError("failed to load XML")

    utils = SimpleNamespace(MJCFObject=Loader)
    monkeypatch.setitem(sys.modules, "robocasa.utils", SimpleNamespace(env_utils=utils))
    monkeypatch.setitem(sys.modules, "robocasa.models.objects.objects", SimpleNamespace(MJCFObject=Loader))

    def run():
        with replay_object_scratch(tmp_path):
            return utils.MJCFObject(name="bowl", mjcf_path=str(model))

    if fail:
        with pytest.raises(RuntimeError, match="failed to load XML"):
            run()
    else:
        assert run().mjcf_path == str(model)
    assert utils.MJCFObject is Loader
    assert temporary and not temporary[0].parent.exists()
    assert list(model.parent.iterdir()) == [model] and model.read_bytes() == b"<mujoco/>"
    utils.MJCFObject = object
    with pytest.raises(ValueError, match="constructor"):
        run()
    assert utils.MJCFObject is object



def test_upstream_object_sibling_uses_scratch_and_keeps_registered_relative_meshes(tmp_path):
    from pathlib import Path
    from local_platform.generation.robocasa_shared.object_scratch import object_factory

    objects = tmp_path / "immutable" / "objects"
    model = objects / "one" / "model.xml"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"<mujoco/>")
    mesh = model.with_name("mesh.obj")
    mesh.write_bytes(b"v 1 2 3")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    class Loader:
        def __init__(self, *, name, mjcf_path, scale):
            link = Path(mjcf_path)
            assert link.samefile(model) and link.parent.is_relative_to(scratch)
            assert (name, scale) == ("selected_by_native", (1, 2, 3))
            sibling = link.with_name("transformed.xml")
            sibling.write_bytes(link.read_bytes())
            self.folder = str(sibling.parent)
            self.resolve_asset_dependency()
            sibling.unlink()

        def resolve_asset_dependency(self):
            self.asset_file = Path(self.folder) / mesh.name

    build = object_factory(Loader, objects, scratch)
    item = build(name="selected_by_native", mjcf_path=str(model), scale=(1, 2, 3))
    assert item.mjcf_path == str(model) and item.asset_file == mesh
    assert sorted(model.parent.iterdir()) == sorted([mesh, model]) and not list(scratch.iterdir())
    elsewhere = tmp_path / "outside.xml"
    elsewhere.write_bytes(model.read_bytes())
    with pytest.raises(ValueError, match="verified ordinary MJCF"):
        build(name="outside", mjcf_path=str(elsewhere), scale=1)


def test_registered_source_relocates_only_verified_bytes_and_preserves_its_pinned_manifest(tmp_path, monkeypatch):
    original, archive, bound, task = miniature_source(tmp_path, monkeypatch)
    output = tmp_path / "inputs/source"
    output.parent.mkdir()
    package.unpack(archive, output, bound, lambda: None)
    package.unpack(archive, output, bound, lambda: None)
    assert (output / "prepared/prepared.hdf5").read_bytes() == b"prepared"
    with pytest.raises(ValueError, match="registered RoboCasa evaluation layout"):
        package.prepare(original, bound["layout"], tmp_path / "extra.zip", assets_manifest=original / robocasa_assets.MANIFEST)
    assert not (tmp_path / "extra.zip").exists()

    new_root = tmp_path / "target-runtime"
    mounts = package.layout(bound["layout"])
    for name, path in mounts.items():
        target = new_root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        (output / name).rename(target)
    sha = task["assets_manifest_sha256"]
    with pytest.raises(ValueError, match="tree binding"):
        robocasa_assets.identity(new_root, expected_manifest_sha256=sha)
    fresh = robocasa_assets.identity(new_root, expected_manifest_sha256=sha, registered_root=original)
    assert fresh["assets_verified"] and fresh["file_count"] == 2 and fresh["manifest_sha256"] == sha
    (new_root / mounts["robosuite"] / "meshes/model.obj").write_bytes(b"v 3 2 1")
    with pytest.raises(ValueError, match="content SHA256"):
        robocasa_assets.identity(new_root, expected_manifest_sha256=sha, registered_root=original)


@pytest.mark.parametrize('field', ['manifest_sha256', 'asset_bindings_sha256'])
def test_catalog_explains_source_drift_without_claiming_the_installation_moved(tmp_path, field):
    from local_platform.generation import catalog_reads

    path = tmp_path / 'input/provenance.json'
    path.parent.mkdir()
    source = {'source': {'id': 'unit'}, 'directory': str(tmp_path / '.local-data/source-replay/unit'),
              'manifest_sha256': 'a' * 64, 'asset_bindings_sha256': 'b' * 64}
    path.write_text(json.dumps({'source_identity': source, 'provenance_path': str(path),
                                'hdf5_path': str(path.with_name('source.hdf5'))}))
    task = {'input_provenance': 'input/provenance.json', 'input_provenance_sha256': sha256(path.read_bytes()).hexdigest()}
    step = {'read': 'generation.robocasa_shared.prepared_input:prepared_input', 'merge': True,
            'arguments': ['runtime_root', 'recipe.task', 'recipe.source']}
    declaration = {'groups': [{'steps': [step], 'error': '输入不可用：'}]}
    recipe = {'task': task, 'source': {**source, field: 'c' * 64}}
    reason = catalog_reads.CatalogReads(tmp_path).apply(declaration, recipe, {}, {'available': True})
    assert reason.startswith('输入不可用：官方源身份与准备记录不一致')
    assert 'different registered installation roots' not in reason


def test_relocated_preparation_requires_the_same_bootstrap_assets_and_source_identity(tmp_path):
    original, new_root = tmp_path / "original", tmp_path / "worker"
    source = {"id": "registered-drawer"}
    relative = ".local-data/generation-inputs/registered-drawer/input/provenance.json"
    task = {"input_provenance": relative}
    asset_path = robocasa_assets.TREES["robocasa"] + "/registered/mesh.obj"
    manifest_name = ".runtimes/robocasa-source/robocasa/models/assets/registered/mesh.obj"
    local = new_root / asset_path
    local.parent.mkdir(parents=True)
    local.write_bytes(b"v 1 2 3")
    checksum = sha256(local.read_bytes()).hexdigest()
    entry = {"path": manifest_name, "sha256": checksum, "size_bytes": local.stat().st_size}
    index = {"assets": [entry]}
    source["source_index_sha256"] = digest(index)
    manifest = new_root / ".local-data/source-replay" / source["id"] / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"index": index}))
    provenance = new_root / relative
    provenance.parent.mkdir(parents=True)

    def pin(value):
        provenance.write_text(json.dumps(value))
        task["input_provenance_sha256"] = sha256(provenance.read_bytes()).hexdigest()

    def identity(root):
        return {"source": source, "directory": str(root / ".local-data/source-replay" / source["id"]),
                "manifest_sha256": "5" * 64, "episodes": [{"key": "one", "steps": 3}],
                "asset_bindings_sha256": digest([{"path": manifest_name, "sha256": checksum,
                                                  "resolved_path": str(root / asset_path)}])}

    record = {"source_identity": identity(original), "hdf5_path": str((original / relative).with_name("source.hdf5")),
              "provenance_path": str(original / relative)}
    pin(record)
    localized, registered = prepared_input(new_root, task, identity(new_root))
    assert registered == original and localized["source_identity"] == identity(new_root)
    assert localized["hdf5_path"] == str((new_root / relative).with_name("source.hdf5"))
    assert json.loads(provenance.read_text()) == record
    provenance.write_bytes(provenance.read_bytes() + b" ")
    with pytest.raises(ValueError, match="provenance file"):
        prepared_input(new_root, task, identity(new_root))
    pin({**record, "hdf5_path": str(tmp_path / "unrelated/source.hdf5")})
    with pytest.raises(ValueError, match="installation roots"):
        prepared_input(new_root, task, identity(new_root))
    for changed in ({"manifest_sha256": "4" * 64}, {"episodes": []}, {"asset_bindings_sha256": "6" * 64}):
        pin({**record, "source_identity": {**record["source_identity"], **changed}})
        with pytest.raises(ValueError, match="original source identity"):
            prepared_input(new_root, task, identity(new_root))
    pin(record)
    manifest.write_text(json.dumps({"index": {"assets": []}}))
    with pytest.raises(ValueError, match="pinned source index"):
        prepared_input(new_root, task, identity(new_root))


@pytest.mark.parametrize("change", ["budget", "extra", "modified"])
def test_source_package_rejects_unbound_files_without_installing_partial_inputs(tmp_path, monkeypatch, change):
    _, archive, bound, _ = miniature_source(tmp_path, monkeypatch)
    other = tmp_path / "changed.zip"
    with ZipFile(archive) as source, ZipFile(other, "w") as updated:
        for m in source.infolist():
            raw = source.read(m)
            if change == "modified" and m.filename == "prepared/prepared.hdf5":
                raw = b"modified"
            updated.writestr(m, raw)
        if change == "extra":
            updated.writestr("prepared/unregistered.bin", b"unregistered")
            bound["file_count"] += 1
            bound["expanded_bytes"] += len(b"unregistered")
    if change == "budget":
        bound["expanded_bytes"] -= 1
    destination = tmp_path / "mounted"
    with pytest.raises(ValueError):
        package.unpack(other, destination, bound, lambda: None)
    assert not destination.exists()


@pytest.mark.parametrize("key, module", [
    ("OpenCabinet", "robocasa_mimicgen_open_multi_door"),
    ("OpenFridge", "robocasa_mimicgen_open_multi_door"),
    ("CloseCabinet", "robocasa_mimicgen_multi_door"),
    ("CloseFridge", "robocasa_mimicgen_multi_door"),
])
def test_dynamic_door_uses_the_specific_registered_source_reader(key, module):
    from local_platform.generation import robocasa_mimicgen_multi_door_runtime as close
    from local_platform.generation.robocasa_mimicgen_open_multi_door import runtime as opening
    layout = source_layout.PREFIX + key
    expected = opening if module.endswith("open_multi_door") else close
    source = expected.task_binding(key)
    assert source_layout.registration(layout) == source == package._registration(layout)
    assert source_layout.layout(layout) == package.layout(layout)
    with pytest.raises(ValueError):
        runtime.task_binding(key)


def test_initializer_resolves_native_mount_paths_without_provider_imports():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-ISB", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from local_platform.cluster_execution.artifact_store import source_layout
for key in ("OpenDrawer", "CloseDrawer", "PickPlaceCounterToSink", "OpenCabinet", "CloseFridge",
            "PickPlaceCabinetToCounter", "OpenFridgeDrawer"):
    assert source_layout.layout("robocasa-mimicgen/" + key)["prepared"]
assert not any(module.startswith("local_platform.generation") for module in sys.modules)
"""], check=True, cwd=source_layout.ROOT)


def test_every_configured_mimicgen_mount_preserves_requested_preparation():
    import pathlib
    folder = pathlib.Path(__file__).resolve().parents[2] / robocasa_inputs.TASKS
    names = sorted({f.stem for f in folder.glob("*.json")} | set(robocasa_inputs.DEDICATED))
    assert {"PickPlaceCabinetToCounter", "OpenCabinet", "OpenDrawer", "CloseDrawer", "PickPlaceCounterToSink"} <= set(names)
    for key in names:
        name = source_layout.PREFIX + key
        definition, task = package._registration(name)
        mounts = source_layout.layout(name)
        assert definition["source"]["task_id"] == key
        assert mounts["prepared"] + "/input/provenance.json" == task["input_provenance"]
        assert mounts["prepared"] + "/prepared.hdf5" == task["prepared"]["path"]
        assert mounts["demonstrations"] == ".local-data/source-replay/" + definition["source"]["id"]
        assert package.layout(name) == mounts


@pytest.mark.parametrize("bad", ["foreign-root", "wrong-provider", "foreign-task", "wrong-sha", "nested"])
def test_direct_preparation_requires_a_matching_registered_task(bad):
    import copy
    key = "PickPlaceCabinetToCounter"
    data = copy.deepcopy(source_layout.registration(source_layout.PREFIX + key)[0])
    task = data["runtime"]
    root = source_layout.mount_paths(data, task)["prepared"]
    assert root.endswith("/" + data["source"]["id"])
    if bad == "foreign-root":
        task["input_provenance"] = root + "2/input/provenance.json"
        task["prepared"]["path"] = root + "2/prepared.hdf5"
    elif bad == "wrong-provider":
        task["provider_id"] = "robocasa_mimicgen_open_fridge"
    elif bad == "foreign-task":
        data["source"]["task_id"] = "OpenCabinet"
    elif bad == "wrong-sha":
        task["prepared"]["source_input_sha256"] = "a" * 64
    else:
        task["input_provenance"] = root + "/other/branch/input/provenance.json"
        task["prepared"]["path"] = root + "/other/branch/prepared.hdf5"
    with pytest.raises(ValueError, match="registered layout"):
        source_layout.mount_paths(data, task)


@pytest.mark.parametrize("bad", ["foreign-provider", "foreign-module", "subtasks", "no-task", "foreign-source",
                                 "direction", "object", "order", "template", "interface", "non-mimicgen"])
def test_dynamic_door_refuses_an_unrelated_provider_or_missing_stage(tmp_path, monkeypatch, bad):
    from pathlib import Path
    import shutil
    key = "OpenCabinet"
    definition, task = source_layout.registration(source_layout.PREFIX + key)
    module = "robocasa_mimicgen_open_multi_door"
    provider_path = Path("local_platform/generation/providers") / (task["provider_id"] + ".json")
    provider = json.loads((source_layout.ROOT / provider_path).read_text())
    config = robocasa_inputs.TASKS + "/" + key + ".json"
    if bad == "foreign-provider":
        task["provider_id"] = "robocasa_mimicgen_close_cabinet"
        provider["id"] = task["provider_id"]
        provider_path = provider_path.with_name(task["provider_id"] + ".json")
    elif bad == "foreign-module":
        provider["module"] = "robocasa_mimicgen_tasks"
    elif bad == "subtasks":
        task["official_subtasks"].pop()
    elif bad == "foreign-source":
        definition["source"]["task_id"] = "OpenFridge"
    elif bad == "direction":
        task["official_subtasks"][1]["effective"]["subtask_term_signal"] = "stage_close_door_1"
    elif bad == "object":
        task["official_subtasks"][0]["raw"]["object_ref"] = "door_1"
    elif bad == "order":
        task["official_subtasks"].reverse()
    elif bad == "template":
        task["template"] = task["template"].replace("OpenCabinet", "CloseCabinet")
    elif bad == "interface":
        task["prepared"]["interface_name"] = "MG_CloseCabinet"
    elif bad == "non-mimicgen":
        definition["benchmark_id"] = "robocasa"
    else:
        provider["sources"].remove(config)
    for name in provider["sources"]:
        if name == config:
            continue
        before = source_layout.ROOT / name
        after = tmp_path / name
        after.parent.mkdir(exist_ok=True, parents=True)
        if before.is_dir():
            after.mkdir(exist_ok=True)
        else:
            after.touch()
    file = Path("local_platform/generation") / module / "__init__.py"
    (tmp_path / file).parent.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(source_layout.ROOT / file, tmp_path / file)
    for path, value in [(provider_path, provider), (Path(config), definition)]:
        (tmp_path / path).parent.mkdir(exist_ok=True, parents=True)
        (tmp_path / path).write_text(json.dumps(value))
    monkeypatch.setattr(source_layout, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="registered native mount|matching image-owned"):
        source_layout.registration(source_layout.PREFIX + key)


def test_package_rejects_disagreement_with_static_mount_identity(monkeypatch):
    key = "PickPlaceCabinetToCounter"
    original = runtime.task_binding(key)
    monkeypatch.setattr(runtime, "task_binding", lambda _: (original[0], {**original[1], "provider_id": "other"}))
    with pytest.raises(ValueError, match="mount registration"):
        package.layout(source_layout.PREFIX + key)


@pytest.mark.parametrize("key", ["PickPlaceCounterToSink", "OpenDrawer", "CloseDrawer"])
def test_dedicated_registries_agree_with_the_original_preparation_and_source(key):
    from local_platform.generation import robocasa_mimicgen_runtime, robocasa_sources
    from local_platform.generation.robocasa_mimicgen_drawers import runtime as drawer_runtime, source as drawers
    layout = source_layout.PREFIX + key
    definition, task = source_layout.registration(layout)
    if key == "PickPlaceCounterToSink":
        original = json.loads(robocasa_mimicgen_runtime.DEFINITION.read_bytes())
        source = robocasa_sources.definition(original["source_id"])
        assert source["id"].endswith("-bootstrap-v2")
    else:
        _, original = drawer_runtime.task_binding(key)
        source = drawers._definition(key)
        assert original["recipe_id"] == f"robocasa.{key}.mimicgen.v1"
    assert definition == {"source": source}
    assert task == original and task["source_id"] == source["id"]
    assert package._registration(layout) == (definition, original)
    with pytest.raises(ValueError):
        runtime.task_binding(key)


@pytest.mark.parametrize("key", ["PickPlaceCounterToSink", "OpenDrawer"])
@pytest.mark.parametrize("fault", ["registry", "source", "duplicate", "schema", "provider", "asset", "input", "episode"])
def test_dedicated_registration_rejects_substitutions(monkeypatch, key, fault):
    original = robocasa_inputs._read
    drawer = key == "OpenDrawer"
    registry = "robocasa-registry-sources.json" if drawer else "robocasa-sources.json"
    expected_id = robocasa_inputs.DEDICATED[key]
    binding = "robocasa-mimicgen-drawers.json" if drawer else "robocasa-mimicgen.json"

    def alter(root, path):
        data = original(root, path)
        if path.endswith("/" + registry):
            row, = (row for row in data["sources"] if row["id"] == expected_id)
            if fault == "registry":
                data["schema_version"] = "robocasa-mimicgen-task.v1"
            elif fault == "source":
                row["task_id"] = "CloseDrawer"
            elif fault == "duplicate":
                data["sources"].append(dict(row))
        elif path.endswith("/" + binding):
            item = data["tasks"][key] if drawer else data
            if fault == "schema":
                data["schema_version"] = "robocasa-mimicgen-task.v1"
            elif fault == "asset":
                item["assets_manifest_sha256"] = None
            elif fault == "input":
                item["input_sha256"] = "f" * 64
            elif fault == "episode":
                item["prepared"]["demo_keys"].reverse()
        elif fault == "provider" and "/providers/" in path:
            data["sources"].remove("config/generation/" + registry)
        return data

    monkeypatch.setattr(robocasa_inputs, "_read", alter)
    with pytest.raises(ValueError):
        source_layout.layout(source_layout.PREFIX + key)


@pytest.mark.parametrize("fault", ["other-task", "source-id", "archive", "source-index", "recipe", "dataset", "swapped"])
def test_drawer_source_must_match_the_specific_preparation(monkeypatch, fault):
    original = robocasa_inputs._read

    def alter(root, name):
        data = original(root, name)
        if name.endswith("/robocasa-mimicgen-drawers.json"):
            first, other = (data["tasks"][key] for key in ("OpenDrawer", "CloseDrawer"))
            if fault == "other-task":
                data["tasks"]["OpenDrawer"] = other
            elif fault == "swapped":
                first["prepared"] = other["prepared"]
            else:
                field = {"source-id": "source_id", "archive": "source_archive_sha256",
                         "source-index": "source_index_sha256", "recipe": "recipe_id", "dataset": "dataset_meta_sha256"}
                first[field[fault]] = other[field[fault]]
        return data

    monkeypatch.setattr(robocasa_inputs, "_read", alter)
    with pytest.raises(ValueError):
        source_layout.layout(source_layout.PREFIX + "OpenDrawer")


@pytest.mark.parametrize("fault", ["identity", "missing-task", "input", "source-id", "count", "order", "filter"])
def test_preparation_cannot_select_another_demonstration_even_if_rehashed(tmp_path, monkeypatch, fault):
    root, _, binding, task = miniature_source(tmp_path, monkeypatch)
    path = root / task["input_provenance"]
    proof = json.loads(path.read_bytes())
    if fault == "identity":
        proof["source_identity"]["source"]["task_id"] = "CloseDrawer"
    elif fault == "missing-task":
        proof.pop("task_id")
    elif fault == "input":
        proof["sha256"] = "1" * 64
    elif fault == "source-id":
        proof["source_id"] = "other"
    elif fault == "count":
        proof["selection"]["n"] = 9
    elif fault == "order":
        proof["selected_episodes"].reverse()
    else:
        proof["selection"]["filter_key"] = "train"
    path.write_text(json.dumps(proof))
    task["input_provenance_sha256"] = sha256(path.read_bytes()).hexdigest()
    destination = tmp_path / "rejected.zip"
    with pytest.raises(ValueError, match="Prepared demonstration"):
        package.prepare(root, binding["layout"], destination)
    assert not destination.exists()
