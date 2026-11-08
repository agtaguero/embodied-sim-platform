"""Source integrity and isolation checks for the bounded asset installer."""
import hashlib
import importlib.util
from pathlib import Path

import pytest


_PATH = Path(__file__).resolve().parents[1] / "scripts/setup/setup_robodojo_assets.py"
_SPEC = importlib.util.spec_from_file_location("robodojo_asset_setup", _PATH)
installer = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(installer)


def object_entry(path, data, *, lfs=False):
    entry = {"type": "file", "path": path, "size": len(data),
             "oid": hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()}
    if lfs:
        entry["lfs"] = {"size": len(data), "oid": hashlib.sha256(data).hexdigest()}
    return entry


def test_inference_closure_excludes_training_state():
    entries = [object_entry("ckpt/59999/" + name, b"x") for name in
               ("params/d/a", "params/_METADATA", "assets/arx_x5_sim/norm_stats.json",
                "_CHECKPOINT_METADATA", "train_state/d/a", "other_model.safetensors")]
    result = installer.normalize_tree(entries, {
        "prefix": "ckpt/59999", "include": ["params/", "assets/arx_x5_sim/norm_stats.json", "_CHECKPOINT_METADATA"]})
    assert len(result) == 4
    assert all("train_state" not in item["path"] for item in result)


@pytest.mark.parametrize("path", ["Assets/../secret", "Assets//a", "Assets/./a", "Assets/a\\b", "Other/file"])
def test_untrusted_remote_paths_rejected(path):
    with pytest.raises(ValueError):
        installer.normalize_tree([object_entry(path, b"a")], {"prefix": "Assets"})


def test_duplicate_and_inconsistent_lfs_metadata_rejected():
    entry = object_entry("Assets/a", b"a", lfs=True)
    with pytest.raises(ValueError, match="Duplicate"):
        installer.normalize_tree([entry, entry], {"prefix": "Assets"})
    entry["lfs"]["size"] += 1
    with pytest.raises(ValueError, match="LFS"):
        installer.normalize_tree([entry], {"prefix": "Assets"})


@pytest.mark.parametrize("lfs", [False, True])
def test_file_verification_detects_same_size_corruption(tmp_path, lfs):
    payload = b"official asset bytes"
    item = installer.normalize_tree([object_entry("Assets/a", payload, lfs=lfs)], {"prefix": "Assets"})[0]
    target = tmp_path / "asset"
    target.write_bytes(payload)
    assert installer.verify_file(target, item)["sha256"] == hashlib.sha256(payload).hexdigest()
    target.write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError, match="digest mismatch"):
        installer.verify_file(target, item)


def test_inventory_digest_binds_paths_despite_equal_size_and_count():
    files = installer.normalize_tree([object_entry("Assets/a", b"x")], {"prefix": "Assets"})
    component = {"file_count": 1, "total_bytes": 1,
                 "inventory_sha256": hashlib.sha256(installer.canonical(files)).hexdigest()}
    installer.validate_inventory(files, component)
    files[0]["path"] = "Assets/b"
    with pytest.raises(ValueError, match="reviewed pinned inventory"):
        installer.validate_inventory(files, component)


def test_target_cannot_escape_through_symlink_or_parent(tmp_path):
    root = tmp_path / "download"
    root.mkdir()
    (root / "Assets").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        installer.safe_target(root, "Assets/keep")
    with pytest.raises(ValueError, match="escapes"):
        installer.safe_target(root, "../keep")


def test_existing_file_verified_offline_without_download(tmp_path, monkeypatch):
    target = tmp_path / "Assets/file"
    target.parent.mkdir()
    target.write_bytes(b"known")
    item = installer.normalize_tree([object_entry("Assets/file", b"known", lfs=True)], {"prefix": "Assets"})[0]
    result = installer.acquire(tmp_path, item, {}, offline=True)
    assert result["sha256"] == item["lfs_sha256"]
    target.unlink()
    with pytest.raises(ValueError, match="Missing file"):
        installer.acquire(tmp_path, item, {}, offline=True)


def test_atomic_report_refuses_symlink(tmp_path):
    protected = tmp_path / "protected"
    protected.write_text("keep")
    report = tmp_path / "installation.json"
    report.symlink_to(protected)
    with pytest.raises(ValueError, match="symlink"):
        installer.atomic_json(report, {"x": 1})
    assert protected.read_text() == "keep"
