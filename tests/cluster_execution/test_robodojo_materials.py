"""The source PVC supplies a private set of renderer inputs, never an editable USD tree."""
from hashlib import sha256
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.robodojo import action_evidence as action, camera_materials as camera, contracts
from scripts.dev import robodojo_kit_store as store


@pytest.fixture
def materials(tmp_path, monkeypatch):
    lock, _ = camera.load(contracts.ROOT)
    incoming = tmp_path / "releases"
    for name in lock["files"]:
        path = incoming / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = name.encode()
        path.write_bytes(data)
        lock["files"][name] = dict(bytes=len(data), sha256=sha256(data).hexdigest())
    source = tmp_path / camera.LOCK
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(lock))
    library = tmp_path / "library"
    (library / "blobs/sha256").mkdir(parents=True)
    (library / "manifests").mkdir()
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(contracts, "ROOT", tmp_path)
    return SimpleNamespace(source=source, incoming=incoming, pins=lock, library=library,
                           output=camera.directory(tmp_path))


def ingest(m):
    return store.review(m.library, inputs=m.incoming, camera_materials=True, reserve=0)


def readonly(monkeypatch):
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))


def test_camera_rebuild_from_library_and_read_only_mount(materials, tmp_path, monkeypatch):
    m = materials
    report = ingest(m)
    assert not report["simulator_started"] and not report["release_eligible"]
    assert report["new_blob_bytes"] == sum(p["bytes"] for p in m.pins["files"].values())
    again = ingest(m)
    assert not again["catalog_created"] and again["new_blob_bytes"] == 0
    assert camera.subpath(tmp_path) == "robodojo-kit/" + report["lock_sha256"] + "/camera"
    m.incoming.rename(tmp_path / "detached")
    m.output.parent.mkdir(parents=True)
    assert store.review(m.library, camera_materials=True, output=m.output)["output_created"]
    assert store.review(m.library, camera_materials=True, verify=m.output)["directory_checked"]
    with pytest.raises(FileExistsError):
        store.review(m.library, camera_materials=True, output=m.output)
    with pytest.raises(ValueError, match="directory"):
        camera.verify(tmp_path, tmp_path)
    readonly(monkeypatch)
    assert camera.verify(tmp_path, tmp_path) == dict(lock_sha256=report["lock_sha256"],
                                                    object_sha256=m.pins["object_sha256"], files=9)


@pytest.mark.parametrize("fault", ["url", "source", "duplicate", "bad-path", "missing", "size", "hash", "link", "parent"])
def test_damaged_materials_never_publish_a_catalog(materials, tmp_path, fault):
    m = materials
    first = "Metals/Aluminum_Cast.mdl"
    item = m.incoming / first
    if fault == "url":
        m.pins["base_url"] = "https://example.invalid/"
    elif fault == "source":
        m.pins["asset_revision"] = "0" * 40
    elif fault == "bad-path":
        texture = next(name for name in m.pins["files"] if name.endswith(".png"))
        m.pins["files"]["../outside.png"] = m.pins["files"].pop(texture)
    elif fault == "missing":
        item.rename(tmp_path / "moved")
    elif fault == "hash":
        item.write_bytes(b"?" * item.stat().st_size)
    elif fault == "size":
        item.write_bytes(b"!")
    elif fault in {"link", "parent"}:
        target = item.parent if fault == "parent" else item
        target.symlink_to(target.rename(tmp_path / "other"))
    raw = json.dumps(m.pins)
    m.source.write_text('{"files": {},' + raw[1:] if fault == "duplicate" else raw)
    with pytest.raises((ValueError, OSError)):
        ingest(m)
    assert not list((m.library / "manifests").iterdir())


@pytest.mark.parametrize("fault", ["unexpected", "link", "bad-content", "writable-child", "missing"])
def test_pod_rejects_a_modified_mount(materials, tmp_path, monkeypatch, fault):
    m = materials
    m.output.parent.mkdir(parents=True)
    m.incoming.rename(m.output)
    texture = m.output / next(name for name in m.pins["files"] if name.endswith(".png"))
    if fault == "unexpected":
        (texture.parent / "foreign.png").write_bytes(b"x")
    elif fault == "bad-content":
        texture.write_bytes(b"x" * texture.stat().st_size)
    elif fault == "missing":
        texture.rename(tmp_path / "out")
    elif fault == "link":
        texture.symlink_to(texture.rename(tmp_path / "target"))
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(
        f_flag=0 if fault == "writable-child" and p == texture else os.ST_RDONLY))
    with pytest.raises(ValueError, match="[Mm]aterial"):
        camera.verify(tmp_path, tmp_path)


def test_aliases_only_in_private_child_after_kit_and_before_scene(materials, tmp_path, monkeypatch):
    m = materials
    client = Mock()
    monkeypatch.setitem(sys.modules, "omni", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "omni.client", client)
    monkeypatch.setattr(sys, "prefix", str(camera.runtime_env(tmp_path, "robodojo")))
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_HOME", "/tmp/robodojo-home")
    monkeypatch.setenv("HOME", str(tmp_path))

    class Launcher:
        def __init__(self, args):
            assert args == "native"
            client.set_alias.assert_not_called()

    def scene(module, *, run_name, alter_sys):
        assert (module, run_name, alter_sys) == ("src.eval_client.main", "__main__", False)
        Launcher("native")
        assert [c.args for c in client.set_alias.call_args_list] == [
            (camera.BASE + name, (m.output / name).as_uri()) for name in m.pins["files"]]
        raise RuntimeError("scene failed")

    original = Launcher.__init__
    monkeypatch.setattr(action.runpy, "run_module", scene)
    readonly(monkeypatch)
    with pytest.raises(ValueError, match="private"):
        action.run_with_camera_materials(Launcher)
    monkeypatch.setenv("HOME", "/tmp/robodojo-home")
    with pytest.raises(RuntimeError, match="scene failed"):
        action.run_with_camera_materials(Launcher)
    assert Launcher.__init__ is original
