from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from local_platform.cluster_execution.artifact_store import libero_inputs, native_package, source_layout


def miniature(root):
    demo = b"registered demonstration bytes"
    source = {"id": "libero-suite-fixture", "benchmark_id": "libero", "size_bytes": len(demo),
              "sha256": sha256(demo).hexdigest()}
    runtime = {}
    mounts = libero_inputs.mounts(source)
    for area in libero_inputs.TREES:
        file = root / mounts[area] / "ordinary" / "content"
        file.parent.mkdir(parents=True)
        raw = area.encode()
        file.write_bytes(raw)
        row = b"ordinary/content\0" + sha256(raw).hexdigest().encode() + b"\n"
        runtime[area] = {"files": 1, "bytes": len(raw), "sha256": sha256(row).hexdigest()}
    directory = root / mounts["demonstrations"]
    directory.mkdir(parents=True)
    manifest = {"schema_version": "generation-source.v1", "source": source,
                "episodes": [{"key": "demo_0", "steps": 2}]}
    (directory / "trajectory.h5").write_bytes(demo)
    (directory / "manifest.json").write_text(json.dumps(manifest))
    return (source, runtime), "libero-suite/" + source["id"]


def test_registered_libero_mounts_use_the_enrolled_demonstration_and_upstream_trees():
    name = "libero-suite/libero-suite-90-close-top-drawer"
    source, runtime = source_layout.registration(name)
    assert source["files"] == {"trajectory.h5": {"sha256": source["sha256"], "size_bytes": source["size_bytes"]}}
    assert source_layout.layout(name)["demonstrations"] == ".local-data/source-replay/" + source["id"]
    for area in libero_inputs.TREES:
        assert len(runtime[area]["sha256"]) == 64 and runtime[area]["files"] > 0
        assert source_layout.layout(name)[area] == ".runtimes/sources/libero-source/libero/libero/" + area
    with pytest.raises(ValueError, match="Unregistered"):
        source_layout.registration("libero-suite/libero-suite-missing")
    with pytest.raises(ValueError, match="Invalid"):
        source_layout.registration("libero-suite/../unregistered")


def test_libero_input_roundtrip_verifies_each_native_tree_and_exact_episode_file(tmp_path):
    root = tmp_path / "original"
    registered, name = miniature(root)
    archive = tmp_path / "source.zip"
    binding = native_package.prepare(root, name, archive, registered)
    assert binding["file_count"] == 6 and binding["archive"]["sha256"] == sha256(archive.read_bytes()).hexdigest()
    target = tmp_path / "staged"
    native_package.unpack(archive, target, binding, lambda: None, registered)
    native_package.unpack(archive, target, binding, lambda: None, registered)
    for area in libero_inputs.TREES:
        assert (target / area / "ordinary/content").read_bytes() == area.encode()
    assert (target / "demonstrations/trajectory.h5").read_bytes() == b"registered demonstration bytes"
    (target / "assets/ordinary/content").write_bytes(b"change")
    with pytest.raises(ValueError):
        native_package.unpack(archive, target, binding, lambda: None, registered)


@pytest.mark.parametrize("modified", ["trajectory", "index", "manifest"])
def test_changed_libero_input_members_leave_no_partially_mounted_tree(tmp_path, modified):
    root = tmp_path / "original"
    registered, name = miniature(root)
    archive = tmp_path / "source.zip"
    binding = native_package.prepare(root, name, archive, registered)
    updated = tmp_path / "changed.zip"
    with ZipFile(archive) as origin, ZipFile(updated, "w") as dest:
        for member in origin.infolist():
            data = origin.read(member)
            if modified == "trajectory" and member.filename == "demonstrations/trajectory.h5":
                data = b"x" * len(data)
            elif modified == "index" and member.filename == libero_inputs.INDEX:
                rows = json.loads(data)
                rows["assets"][0][2] = "0" * 64
                data = json.dumps(rows, separators=(",", ":"), sort_keys=True).encode()
            elif modified == "manifest" and member.filename == "demonstrations/manifest.json":
                row = json.loads(data)
                row["episodes"].append(row["episodes"][0])
                data = json.dumps(row).encode()
            dest.writestr(member, data)
    with ZipFile(updated) as changed:
        binding["expanded_bytes"] = sum(m.file_size for m in changed.infolist())
    with pytest.raises(ValueError):
        native_package.unpack(updated, tmp_path / "target", binding, lambda: None, registered)
    assert not (tmp_path / "target").exists()
