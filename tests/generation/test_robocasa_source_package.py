from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from local_platform.generation import robocasa_source_package as package
from local_platform.cluster_execution.artifact_store import source_layout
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
    source = {"id": source_id}
    monkeypatch.setattr(package, "task_binding", lambda name: ({"source": source}, task))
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
    task["input_provenance_sha256"] = put("prepared/input/provenance.json", json.dumps(
        {"source_identity": {"manifest_sha256": manifest}, "size_bytes": 7}).encode())
    for tree in robocasa_assets.TREES:
        put(tree + "/meshes/model.obj", b"v 1 2 3")
    receipt = robocasa_assets.prepare_manifest(original)
    task["assets_manifest_sha256"] = receipt["manifest_sha256"]
    archive = tmp_path / package.ARCHIVE
    bound = package.prepare(original, binding, archive)
    return original, archive, bound, task


def test_pod_mounts_match_the_registered_native_reader():
    name = "robocasa-mimicgen/OpenFridgeDrawer"
    assert source_layout.registration(name) == runtime.task_binding("OpenFridgeDrawer")
    assert source_layout.layout(name) == package.layout(name)
    for invalid in ("unknown/OpenFridgeDrawer", "robocasa-mimicgen/../OpenFridgeDrawer"):
        with pytest.raises(ValueError):
            source_layout.layout(invalid)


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
