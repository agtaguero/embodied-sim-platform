"""Synthetic tiny archives test offline installation, never model acceptance."""
from dataclasses import replace
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile

import pytest

from scripts.setup import install_robotwin_pi05_archive as install


TOP = install.OFFICIAL.top_level


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def member(name, data=b"synthetic fixture", *, kind=tarfile.REGTYPE, **attributes):
    info = tarfile.TarInfo(name)
    info.type, info.mode, info.mtime = kind, 0o777, 1
    info.size = len(data) if kind == tarfile.REGTYPE else 0
    for key, value in attributes.items():
        setattr(info, key, value)
    return info, data


def make_archive(tmp_path, members, *, format=tarfile.USTAR_FORMAT):
    archive = tmp_path / "explicit-synthetic.tar.gz"
    with tarfile.open(archive, "w:gz", format=format) as stream:
        for info, data in members:
            stream.addfile(info, io.BytesIO(data))
    specification = replace(install.OFFICIAL, size=archive.stat().st_size, sha256=sha(archive))
    return archive, tmp_path / "model", specification


@pytest.fixture
def fixture_archive(tmp_path):
    return make_archive(tmp_path, [
        member(TOP, kind=tarfile.DIRTYPE),
        member(f"{TOP}/29999/params/d/synthetic-shard", b"small synthetic parameter fixture"),
        member(f"{TOP}/29999/assets/explicit-test-asset/norm_stats.json", b'{"synthetic":true}'),
    ])


def stage_for(destination, specification):
    return destination.parent / f".{destination.name}-{specification.revision}.staging"


def test_default_preflight_has_no_installation_and_preserves_cache(fixture_archive):
    archive, destination, spec = fixture_archive
    control = Path(str(archive) + ".aria2")
    control.write_bytes(b"retained original download control")
    before = archive.read_bytes()
    result = install.run(archive, destination, spec=spec)
    assert result["status"] == "preflight_passed"
    assert result["archive_verified"] is True
    assert result["installation_complete"] is result["model_ready"] is result["real_model_forward"] is False
    assert result["official_archive_identity"] is False
    assert result["members"] == result["members_including_extensions"] == 3
    assert not destination.exists() and not stage_for(destination, spec).exists()
    assert archive.read_bytes() == before
    assert control.read_bytes() == b"retained original download control"
    assert Path(str(archive) + ".lock").is_file()


def test_execution_publishes_exact_durable_inventory_without_ready(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    before = archive.read_bytes()
    original_fsync, syncs = os.fsync, []
    def fsync(fd):
        syncs.append(os.readlink(f"/proc/self/fd/{fd}"))
        original_fsync(fd)
    monkeypatch.setattr(install.os, "fsync", fsync)
    result = install.run(archive, destination, execute=True, spec=spec)
    manifest = json.loads((destination / "installation.json").read_text())
    assert result["status"] == "installed_not_ready"
    assert result["published"] is result["installation_complete"] is True
    assert result["model_ready"] is result["real_model_forward"] is result["stage_retained"] is False
    assert result["official_archive_identity"] is False
    assert manifest["schema"] == "robotwin-pi05-installation.v1"
    assert (manifest["revision"], manifest["source_url"], manifest["archive_size"], manifest["archive_sha256"]) == (
        spec.revision, spec.url, spec.size, spec.sha256)
    assert manifest["model_ready"] is False and manifest["validation"] == "not_run"
    installed_paths = {str(p.relative_to(destination)) for p in destination.rglob("*") if p.is_file()}
    assert installed_paths == {entry["path"] for entry in manifest["files"]} | {"installation.json"}
    for entry in manifest["files"]:
        path = destination / entry["path"]
        assert path.stat().st_size == entry["size"] and sha(path) == entry["sha256"]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert any(name.endswith(entry["path"]) for name in syncs)
    assert any(name.endswith("installation.json") for name in syncs)
    assert syncs[-1] == str(destination.parent)
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    assert not stage_for(destination, spec).exists()
    assert archive.read_bytes() == before


@pytest.mark.parametrize("change", ["size", "digest"])
def test_rejects_wrong_archive_identity_before_staging(fixture_archive, change):
    archive, destination, spec = fixture_archive
    spec = replace(spec, **({"size": spec.size + 1} if change == "size" else {"sha256": "0" * 64}))
    with pytest.raises(install.InstallError, match="fixed official archive") as error:
        install.run(archive, destination, execute=True, spec=spec)
    assert error.value.report["archive_verified"] is False
    assert not destination.exists() and not stage_for(destination, spec).exists()


def test_shared_archive_lock_blocks_before_reading_archive(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    monkeypatch.setattr(install, "_hash_archive", lambda *_: pytest.fail("read archive while another owner holds lock"))
    with Path(str(archive) + ".lock").open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(install.InstallError, match="lock is held"):
            install.run(archive, destination, execute=True, spec=spec)
    assert not destination.exists()


@pytest.mark.parametrize("kind", ["archive-symlink", "parent-symlink", "archive-hardlink", "lock-symlink", "lock-hardlink", "relative"])
def test_rejects_aliased_archive_paths(fixture_archive, tmp_path, kind):
    archive, destination, spec = fixture_archive
    if kind == "archive-symlink":
        alias = tmp_path / "alias.tar.gz"
        alias.symlink_to(archive)
        archive = alias
    elif kind == "parent-symlink":
        alias = tmp_path / "alias-parent"
        alias.symlink_to(tmp_path, target_is_directory=True)
        archive = alias / archive.name
    elif kind == "archive-hardlink":
        os.link(archive, tmp_path / "alias.tar.gz")
    elif kind == "lock-symlink":
        Path(str(archive) + ".lock").symlink_to(tmp_path / "unrelated")
    elif kind == "lock-hardlink":
        unrelated = tmp_path / "unrelated"
        unrelated.write_text("retained")
        os.link(unrelated, Path(str(archive) + ".lock"))
    else:
        archive = Path(archive.name)
    with pytest.raises(install.InstallError):
        install.run(archive, destination, execute=True, spec=spec)
    assert not destination.exists()


@pytest.mark.parametrize("kind", ["destination-file", "destination-directory", "destination-symlink", "stage"])
def test_existing_destination_or_stage_is_never_overwritten(fixture_archive, kind):
    archive, destination, spec = fixture_archive
    stage = stage_for(destination, spec)
    if kind == "destination-file":
        destination.write_text("existing configuration")
    elif kind == "destination-directory":
        destination.mkdir()
    elif kind == "destination-symlink":
        destination.symlink_to(destination.with_name("missing-target"))
    else:
        stage.mkdir()
        (stage / "failure-evidence").write_text("previous failed installation")
    with pytest.raises(install.InstallError):
        install.run(archive, destination, execute=True, spec=spec)
    if kind == "stage":
        assert (stage / "failure-evidence").read_text() == "previous failed installation"
    elif kind == "destination-file":
        assert destination.read_text() == "existing configuration"
    elif kind == "destination-symlink":
        assert destination.is_symlink()
    else:
        assert destination.is_dir()


@pytest.mark.parametrize("name", [
    "/absolute", "../outside", f"{TOP}/../outside", f"{TOP}/a//b", f"{TOP}/a/./b",
    "wrong-root/data", TOP, ".", f"{TOP}/a\\b", f"{TOP}/a\nb",
])
def test_rejects_unsafe_or_wrong_root_members_before_staging(tmp_path, name):
    archive, destination, spec = make_archive(tmp_path, [member(name)])
    with pytest.raises(install.InstallError, match="Unsafe or wrong-root"):
        install.run(archive, destination, execute=True, spec=spec)
    assert not destination.exists() and not stage_for(destination, spec).exists()


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE,
                                  tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.GNUTYPE_SPARSE, b"Z"])
def test_rejects_links_sparse_and_special_files(tmp_path, kind):
    archive, destination, spec = make_archive(tmp_path, [member(f"{TOP}/forbidden", kind=kind, linkname="../outside")])
    with pytest.raises(install.InstallError, match="forbidden"):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


@pytest.mark.parametrize("names", [("same", "same"), ("parent", "parent/child"), ("parent/child", "parent")])
def test_rejects_duplicates_and_file_directory_conflicts(tmp_path, names):
    archive, destination, spec = make_archive(tmp_path, [member(f"{TOP}/{name}") for name in names])
    with pytest.raises(install.InstallError, match="Duplicate|conflict"):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


@pytest.mark.parametrize("limit", ["bytes", "members"])
def test_bounds_uncompressed_size_and_member_count(tmp_path, limit):
    archive, destination, spec = make_archive(tmp_path, [member(f"{TOP}/one", b"123456"), member(f"{TOP}/two", b"123456")])
    spec = replace(spec, **({"max_bytes": 10} if limit == "bytes" else {"max_members": 1}))
    with pytest.raises(install.InstallError, match="bound"):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


@pytest.mark.parametrize("format", [tarfile.GNU_FORMAT, tarfile.PAX_FORMAT])
def test_safe_long_names_are_supported_and_extensions_count_toward_limit(tmp_path, format):
    name = f"{TOP}/" + "x" * 100
    archive, destination, spec = make_archive(tmp_path, [member(name)], format=format)
    result = install.run(archive, destination, spec=spec)
    assert result["members"] == 1 and result["members_including_extensions"] == 2
    with pytest.raises(install.InstallError, match="member count"):
        install.run(archive, destination, spec=replace(spec, max_members=1))
    install.run(archive, destination, execute=True, spec=spec)
    assert (destination / name).read_bytes() == b"synthetic fixture"


@pytest.mark.parametrize("headers", [
    {"path": "../outside"}, {"GNU.sparse.map": "0,1"}, {"comment": "x" * (install.MAX_EXTENSION_BYTES + 1)},
])
def test_pax_extensions_cannot_bypass_safety(tmp_path, headers):
    archive, destination, spec = make_archive(tmp_path, [member(f"{TOP}/data", pax_headers=headers)], format=tarfile.PAX_FORMAT)
    with pytest.raises(install.InstallError):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


@pytest.mark.parametrize("invalid", ["empty", "truncated-gzip", "directory-body"])
def test_rejects_invalid_or_empty_archives(tmp_path, invalid):
    members = [] if invalid == "empty" else [member(f"{TOP}/data")]
    if invalid == "directory-body":
        members = [member(TOP, b"x", kind=tarfile.DIRTYPE, size=1)]
    archive, destination, spec = make_archive(tmp_path, members)
    if invalid == "truncated-gzip":
        archive.write_bytes(archive.read_bytes()[:20])
        spec = replace(spec, size=archive.stat().st_size, sha256=sha(archive))
    with pytest.raises(install.InstallError):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


def test_archive_drift_after_preflight_is_blocked(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    original = install._preflight
    def changed(fd, specification):
        result = original(fd, specification)
        info = archive.stat()
        os.utime(archive, ns=(info.st_atime_ns, info.st_mtime_ns + 1))
        return result
    monkeypatch.setattr(install, "_preflight", changed)
    with pytest.raises(install.InstallError, match="Archive changed"):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


def test_failure_during_extraction_retains_stage_and_original_archive(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    original, before = install._copy_member, archive.read_bytes()
    def failure(*args):
        original(*args)
        raise OSError(errno.ENOSPC, "synthetic disk-full injection")
    monkeypatch.setattr(install, "_copy_member", failure)
    with pytest.raises(install.InstallError) as error:
        install.run(archive, destination, execute=True, spec=spec)
    stage = stage_for(destination, spec)
    assert error.value.report["stage_retained"] is True
    assert error.value.report["installation_complete"] is error.value.report["model_ready"] is False
    assert stage.is_dir() and any(path.is_file() for path in stage.rglob("*"))
    assert not (stage / "installation.json").exists() and not destination.exists()
    assert archive.read_bytes() == before


def test_insufficient_space_fails_before_staging(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    monkeypatch.setattr(install.os, "fstatvfs", lambda _: type("Space", (), {"f_bavail": 0, "f_frsize": 4096})())
    with pytest.raises(install.InstallError, match="Insufficient free space"):
        install.run(archive, destination, execute=True, spec=spec)
    assert not stage_for(destination, spec).exists()


def test_atomic_publish_does_not_overwrite_concurrently_created_empty_directory(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    publish = install._publish
    def concurrent(parent, stage, target):
        os.mkdir(target, dir_fd=parent)
        publish(parent, stage, target)
    monkeypatch.setattr(install, "_publish", concurrent)
    with pytest.raises(install.InstallError) as error:
        install.run(archive, destination, execute=True, spec=spec)
    assert error.value.report["stage_retained"] is True
    assert error.value.report["published"] is False
    assert destination.is_dir() and list(destination.iterdir()) == []
    assert (stage_for(destination, spec) / "installation.json").is_file()


def test_post_publish_fsync_failure_reports_publication_without_claiming_completion(fixture_archive, monkeypatch):
    archive, destination, spec = fixture_archive
    publish, fsync, published = install._publish, os.fsync, []
    parent_identity = destination.parent.stat().st_ino
    def wrapped_publish(*args):
        publish(*args)
        published.append(True)
    def fail_parent_sync(fd):
        if published and os.fstat(fd).st_ino == parent_identity:
            raise OSError(errno.EIO, "synthetic publication fsync failure")
        fsync(fd)
    monkeypatch.setattr(install, "_publish", wrapped_publish)
    monkeypatch.setattr(install.os, "fsync", fail_parent_sync)
    with pytest.raises(install.InstallError) as error:
        install.run(archive, destination, execute=True, spec=spec)
    assert error.value.report["published"] is True
    assert error.value.report["stage_retained"] is error.value.report["installation_complete"] is False
    assert (destination / "installation.json").is_file()


def test_real_cli_cannot_accept_synthetic_identity(fixture_archive):
    archive, destination, _ = fixture_archive
    result = subprocess.run([sys.executable, str(Path(install.__file__).resolve()), "--archive", str(archive),
                             "--destination", str(destination), "--execute"], cwd=archive.parent,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2
    report = json.loads(result.stderr)
    assert report["status"] == "blocked" and report["official_archive_identity"] is True
    assert report["archive_verified"] is report["model_ready"] is False
    assert "fixed official archive" in report["reason"]
    assert not destination.exists()


def test_cli_has_no_archive_identity_override(fixture_archive):
    archive, destination, spec = fixture_archive
    with pytest.raises(SystemExit) as error:
        install.main(["--archive", str(archive), "--destination", str(destination), "--sha256", spec.sha256])
    assert error.value.code == 2
