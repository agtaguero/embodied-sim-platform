import os

import pytest

from local_platform.runners import libero


@pytest.fixture
def assets(tmp_path, monkeypatch):
    path = tmp_path / "asset.bin"
    path.write_bytes(b"original asset")
    calls = []
    original = libero._sha256

    def counted(file):
        calls.append(file)
        return original(file)

    monkeypatch.setattr(libero, "_sha256", counted)
    return tmp_path, path, calls


def test_unchanged_tree_reuses_bytes_only_inside_task_session(assets):
    directory, _, calls = assets
    baseline = libero._tree_hash(directory)
    calls.clear()
    with libero.asset_hash_session():
        assert libero._tree_hash(directory) == baseline
        assert libero._tree_hash(directory) == baseline
        assert len(calls) == 1
    assert libero._tree_hash(directory) == baseline
    with libero.asset_hash_session():
        assert libero._tree_hash(directory) == baseline
    assert len(calls) == 3


@pytest.mark.parametrize("change", ["same_size_restored_mtime", "replacement", "added_file", "rename"])
def test_changed_assets_invalidate_cached_tree(assets, change, monkeypatch):
    directory, path, calls = assets
    if change == "same_size_restored_mtime":
        fingerprint = libero._asset_fingerprint(path)
        monkeypatch.setattr(libero, "_asset_fingerprint", lambda _: fingerprint)
    with libero.asset_hash_session():
        original = libero._tree_hash(directory)
        before = path.stat()
        if change == "same_size_restored_mtime":
            path.write_bytes(b"modified asset")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        elif change == "replacement":
            other = directory / "replacement"
            other.write_bytes(b"modified asset")
            os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
            other.replace(path)
        elif change == "added_file":
            (directory / "new.bin").write_bytes(b"new asset")
        else:
            path.rename(directory / "renamed.bin")
        assert libero._tree_hash(directory)["sha256"] != original["sha256"]
        assert len(calls) == 2


def test_change_during_hash_is_rejected_without_caching(assets, monkeypatch):
    directory, path, _ = assets
    fingerprint = libero._asset_fingerprint(path)
    monkeypatch.setattr(libero, "_asset_fingerprint", lambda _: fingerprint)
    original = libero._sha256

    def changing(file):
        value = original(file)
        path.write_bytes(b"different data")
        return value

    monkeypatch.setattr(libero, "_sha256", changing)
    with libero.asset_hash_session():
        with pytest.raises(RuntimeError, match="changed while verifying"):
            libero._tree_hash(directory)


def test_failed_session_does_not_leave_a_cache(assets):
    directory, _, calls = assets
    with pytest.raises(ValueError):
        with libero.asset_hash_session():
            libero._tree_hash(directory)
            raise ValueError("interrupted worker")
    libero._tree_hash(directory)
    assert len(calls) == 2
