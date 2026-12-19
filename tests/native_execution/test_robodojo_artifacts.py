"""Current artifact bytes and setup/preflight exclusion; synthetic tiny assets."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path

import pytest

from local_platform.robodojo import artifacts
from local_platform.robodojo.contracts import verify_seal


@pytest.fixture(scope="module", autouse=True)
def artifact_readers():
    # Keep the shared reader budget, but join our threads before the next
    # benchmark's single-threaded native boundary tests use this process.
    with ThreadPoolExecutor(max_workers=artifacts._READERS) as pool, pytest.MonkeyPatch.context() as patch:
        patch.setattr(artifacts, "_POOL", pool)
        yield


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
    artifacts.verify_installation(root, "assets")
    target = root / "Assets/a"
    target.write_bytes(b"x" * target.stat().st_size)
    with pytest.raises(ValueError, match="digest mismatch"):
        artifacts.verify_installation(root, "assets")


@pytest.mark.parametrize("field", ["files", "revision", "inventory_sha256"])
def test_installation_report_must_match_pinned_inventory_and_current_files(installation, field):
    root, report = installation
    artifacts.verify_installation(root, "assets")
    report[field] = [] if field == "files" else "different"
    (root / "assets.installation.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Installation report differs"):
        artifacts.verify_installation(root, "assets")


def test_in_progress_setup_is_rejected_without_waiting(installation):
    root, _ = installation
    artifacts.verify_installation(root, "assets")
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


def test_unchanged_installation_rereads_current_bytes_without_changing_seal(installation, monkeypatch):
    root, _ = installation
    target = root / "Assets/a"
    original = Path.open
    reads = []

    def opened(path, *args, **kwargs):
        if path == target:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    first = artifacts.verify_installation(root, "assets")
    assert artifacts.verify_installation(root, "assets") == first
    assert len(reads) == 2


def test_mixed_inventory_keeps_pinned_order_and_rechecks_every_shard(tmp_path):
    files, expected = [], []
    for name, content in [('first', b'a' * 1024**2), ('tiny', b'b'), ('largest', b'c' * (2 * 1024**2))]:
        (tmp_path / name).write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()
        identity = ({'lfs_sha256': sha} if name == 'first' else
                    {'git_blob_sha1': hashlib.sha1(f'blob {len(content)}\0'.encode() + content).hexdigest()})
        item = {'path': name, 'size_bytes': len(content), **identity}
        files.append(item)
        expected.append({**item, 'sha256': sha})
    assert artifacts._verified_files(tmp_path, files) == expected
    (tmp_path / 'first').write_bytes(b'd' * 1024**2)
    with pytest.raises(ValueError, match='digest mismatch: first'):
        artifacts._verified_files(tmp_path, files)


def test_simultaneous_checks_share_the_single_allocated_reader(installation, monkeypatch):
    from threading import get_ident

    root, report = installation
    verify, readers = artifacts.verify_file, []

    def record(path, item):
        readers.append(get_ident())
        return verify(path, item)

    with ThreadPoolExecutor(max_workers=1) as pool, ThreadPoolExecutor(max_workers=2) as requests:
        monkeypatch.setattr(artifacts, '_READERS', 1)
        monkeypatch.setattr(artifacts, '_POOL', pool)
        monkeypatch.setattr(artifacts, 'verify_file', record)
        reader = pool.submit(get_ident).result()
        checks = [requests.submit(artifacts.verify_installation, root, 'assets') for _ in range(2)]
        assert all(check.result()['files'] == report['files'] for check in checks)
        assert readers == [reader, reader]


def test_file_rechecked_even_when_fingerprint_matches(installation, monkeypatch):
    from local_platform.native import artifacts as shared_artifacts
    root, report = installation
    target = root / "Assets/a"
    pinned_stamp = shared_artifacts._fingerprint(target.stat())
    monkeypatch.setattr(shared_artifacts, "_fingerprint", lambda _: pinned_stamp)
    artifacts.verify_file(target, report["files"][0])
    before = target.stat()
    target.write_bytes(b"x" * before.st_size)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    with pytest.raises(ValueError, match="digest mismatch"):
        artifacts.verify_file(target, report["files"][0])


def test_cached_file_rechecks_current_expected_digest(installation):
    root, report = installation
    target, item = root / "Assets/a", report["files"][0]
    artifacts.verify_file(target, item)
    with pytest.raises(ValueError, match="digest mismatch"):
        artifacts.verify_file(target, {**item, "lfs_sha256": "0" * 64})


def test_file_changed_during_verification_is_rejected_with_identical_stamps(installation, monkeypatch):
    from local_platform.native import artifacts as shared_artifacts
    root, report = installation
    target, item = root / "Assets/a", report["files"][0]
    artifacts.verify_file(target, item)
    pinned_stamp = shared_artifacts._fingerprint(target.stat())
    monkeypatch.setattr(shared_artifacts, "_fingerprint", lambda _: pinned_stamp)
    original = shared_artifacts._file_digests

    def changed_after_lookup(*args):
        result = original(*args)
        target.write_bytes(b"x" * target.stat().st_size)
        return result

    monkeypatch.setattr(shared_artifacts, "_file_digests", changed_after_lookup)
    with pytest.raises(ValueError, match="changed while verifying"):
        artifacts.verify_file(target, item)


def test_cached_path_replaced_by_link_is_rejected(installation):
    root, report = installation
    target = root / "Assets/a"
    artifacts.verify_file(target, report["files"][0])
    retained = target.with_suffix(".retained")
    target.rename(retained)
    target.symlink_to(retained)
    with pytest.raises(ValueError, match="Missing file or size mismatch"):
        artifacts.verify_file(target, report["files"][0])


def test_git_blob_inventory_is_verified_on_cold_and_warm_reads(installation):
    root, report = installation
    target = root / "Assets/a"
    data = target.read_bytes()
    item = {k: v for k, v in report["files"][0].items() if k not in ("lfs_sha256", "sha256")}
    item["git_blob_sha1"] = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    first = artifacts.verify_file(target, item)
    assert artifacts.verify_file(target, item) == first
    with pytest.raises(ValueError, match="digest mismatch"):
        artifacts.verify_file(target, {**item, "git_blob_sha1": "0" * 40})

def test_planning_checks_report_and_size_and_leaves_same_size_byte_drift_to_launch(installation, monkeypatch):
    root, _ = installation
    original = artifacts.verify_installation(root, "assets")
    with monkeypatch.context() as patch:
        patch.setattr(artifacts, "_verified_files", lambda *_: pytest.fail("planning read weight bytes"))
        assert artifacts.verify_installation(root, "assets", verify_bytes=False) == original
        target = root / "Assets/a"
        target.write_bytes(b"x" * target.stat().st_size)
        assert artifacts.verify_installation(root, "assets", verify_bytes=False) == original
    with pytest.raises(ValueError, match="digest mismatch"):
        artifacts.verify_installation(root, "assets")
    target.write_bytes(b"short")
    with pytest.raises(ValueError, match="size mismatch"):
        artifacts.verify_installation(root, "assets", verify_bytes=False)
