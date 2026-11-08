"""Current artifact bytes and setup/preflight exclusion; synthetic tiny assets."""
import fcntl
import hashlib
import json

import pytest

from local_platform.robodojo import artifacts
from local_platform.robodojo.contracts import verify_seal


@pytest.fixture
def installation(tmp_path, monkeypatch):
    root = tmp_path / "installed"
    root.mkdir()
    target = root / "Assets/a"
    target.parent.mkdir()
    data = b"pinned asset"
    target.write_bytes(data)
    files = [{"path": "Assets/a", "size_bytes": len(data),
              "git_blob_sha1": "0" * 40, "lfs_sha256": hashlib.sha256(data).hexdigest()}]
    component = {"file_count": 1, "total_bytes": len(data),
                 "inventory_sha256": hashlib.sha256(artifacts.canonical(files)).hexdigest()}
    spec = {"repository": "fixture", "revision": "pinned", "components": {"assets": component}}
    (tmp_path / "asset-source.json").write_text(json.dumps(spec))
    monkeypatch.setattr(artifacts, "SPEC", tmp_path)
    (root / ".robodojo-download.lock").touch()
    (root / "assets.inventory.json").write_text(json.dumps(files))
    report = {"schema": "robodojo-asset-installation.v1", "component": "assets", "repository": "fixture",
              "revision": "pinned", "inventory_sha256": component["inventory_sha256"], "total_bytes": len(data),
              "files": [{**files[0], "sha256": files[0]["lfs_sha256"]}]}
    (root / "assets.installation.json").write_text(json.dumps(report))
    return root, report


def test_current_bytes_produce_traceable_identity_without_native_qualification(installation):
    root, _ = installation
    result = artifacts.verify_installation(root, "assets")
    verify_seal(result)
    assert result["root"] == str(root) and len(result["files"]) == 1
    assert not result["native_execution_validated"] and not result["model_inference_validated"]


def test_old_installation_report_cannot_hide_changed_bytes(installation):
    root, _ = installation
    target = root / "Assets/a"
    target.write_bytes(b"x" * target.stat().st_size)
    with pytest.raises(ValueError, match="digest mismatch"):
        artifacts.verify_installation(root, "assets")


@pytest.mark.parametrize("field", ["files", "revision", "inventory_sha256"])
def test_installation_report_must_match_pinned_inventory_and_current_files(installation, field):
    root, report = installation
    report[field] = [] if field == "files" else "different"
    (root / "assets.installation.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Installation report differs"):
        artifacts.verify_installation(root, "assets")


def test_in_progress_setup_is_rejected_without_waiting(installation):
    root, _ = installation
    with (root / ".robodojo-download.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            artifacts.verify_installation(root, "assets")


def test_asset_changed_during_hashing_is_rejected(installation, monkeypatch):
    root, report = installation
    target = root / "Assets/a"
    sha256 = artifacts.hashlib.sha256

    class ChangedHash:
        def __init__(self):
            self.digest = sha256()

        def update(self, data):
            self.digest.update(data)
            # Even replacing with identical bytes invalidates this read session.
            replacement = target.with_suffix(".new")
            replacement.write_bytes(data)
            replacement.replace(target)

    monkeypatch.setattr(artifacts.hashlib, "sha256", ChangedHash)
    with pytest.raises(ValueError, match="changed while verifying"):
        artifacts.verify_file(target, report["files"][0])
