import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def guarded_server(tmp_path):
    scripts = tmp_path / "bin"
    scripts.mkdir()
    name = "k3d-entrypoint-etcd-disk.sh"
    source = Path(__file__).resolve().parents[2] / "config/kubernetes/k3d" / name
    hook = scripts / name
    shutil.copy2(source, hook)
    state = tmp_path / "state"
    disk = state / "control-plane-ssd"
    db = state / "server/db"
    db.mkdir(parents=True)
    (disk / "etcd/member/snap").mkdir(parents=True)
    (disk / "etcd/member/wal").mkdir()
    (disk / ".sim-workstation-etcd-disk").write_text("data1-uuid\n")
    (db / ".sim-etcd-disk").write_text("data1-uuid /dedicated/root state-uuid\n")
    (db / "etcd").symlink_to("../../control-plane-ssd/etcd")
    (disk / "etcd/member/snap/db").write_bytes(b"backend")
    (disk / "etcd/member/wal/1.wal").write_bytes(b"log")
    # The existing mount guard checks real kernel mounts on the node.
    guard = scripts / "k3d-entrypoint-runtime-disk.sh"
    guard.write_text(
        '#!/bin/sh\nset -eu\ntest "$1" = "$3/server/db/.sim-etcd-disk"\n'
        'test "$2" = "$3/control-plane-ssd"\ntest ! -e "$3/mount-failed"\n'
    )
    guard.chmod(0o755)
    return hook, state


@pytest.mark.parametrize("fault", ["healthy", "mount", "config", "marker", "link", "backend", "wal"])
def test_only_complete_member_on_the_verified_mount_starts(guarded_server, fault):
    hook, state = guarded_server
    disk = state / "control-plane-ssd"
    db = state / "server/db"
    if fault == "mount":
        (state / "mount-failed").touch()
    elif fault == "config":
        (db / ".sim-etcd-disk").unlink()
    elif fault == "marker":
        (disk / ".sim-workstation-etcd-disk").write_text("different-uuid\n")
    elif fault == "link":
        (db / "etcd").unlink()
        (db / "etcd").mkdir()
    elif fault == "backend":
        (disk / "etcd/member/snap/db").write_bytes(b"")
    elif fault == "wal":
        (disk / "etcd/member/wal/1.wal").unlink()
    result = subprocess.run([hook, state], capture_output=True)
    assert (result.returncode == 0) == (fault == "healthy"), result.stderr
    if fault != "healthy":
        assert b"K3s etcd disk check:" in result.stderr


def test_unmounted_member_on_state_disk_cannot_start(guarded_server):
    hook, state = guarded_server
    mount_check = "k3d-entrypoint-runtime-disk.sh"
    source = Path(__file__).resolve().parents[2] / "config/kubernetes/k3d" / mount_check
    shutil.copy2(source, hook.parent / mount_check)
    result = subprocess.run([hook, state], capture_output=True)
    assert result.returncode != 0


@pytest.mark.parametrize("relative", ["snap/db", "wal/2.wal", "snap"])
def test_member_rejects_redirected_files_and_directories(guarded_server, relative):
    hook, state = guarded_server
    path = state / "control-plane-ssd/etcd/member" / relative
    original = state / "moved"
    if path.exists():
        path.rename(original)
    else:
        original.write_bytes(b"second segment")
    path.symlink_to(original)
    result = subprocess.run([hook, state], capture_output=True, text=True)
    assert result.returncode != 0 and str(path) in result.stderr


@pytest.mark.parametrize("relative", ["snap/db", "wal/2.wal"])
def test_every_file_must_resolve_to_the_enrolled_device(guarded_server, relative, tmp_path):
    hook, state = guarded_server
    member = state / "control-plane-ssd/etcd/member"
    (member / "wal/2.wal").write_bytes(b"second segment")
    stat = tmp_path / "stat"
    stat.write_text(
        '#!/bin/sh\nset -eu\n'
        'if [ "$1" = "-Lc" ] && [ "$3" = "$FOREIGN_FILE" ]; then echo 0; '
        'else exec "$REAL_STAT" "$@"; fi\n'
    )
    stat.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}",
               REAL_STAT=shutil.which("stat"), FOREIGN_FILE=str(member / relative))
    result = subprocess.run([hook, state], env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "resides outside" in result.stderr


def test_etcd_only_install_has_one_startup_hook(guarded_server, tmp_path):
    hook, state = guarded_server
    entrypoints = tmp_path / "entrypoint"
    entrypoints.mkdir()
    enabled = entrypoints / hook.name
    enabled.symlink_to(hook)
    assert list(entrypoints.glob("k3d-entrypoint-*.sh")) == [enabled]
    subprocess.run([enabled, state], check=True)


def test_invalid_companion_is_reported_at_its_installed_path(guarded_server):
    hook, state = guarded_server
    guard = hook.with_name("k3d-entrypoint-runtime-disk.sh")
    guard.chmod(0o644)
    result = subprocess.run([hook, state], capture_output=True, text=True)
    assert result.returncode != 0
    assert "missing executable disk check " + str(guard) in result.stderr


def test_single_file_hook_finds_guard_in_libexec(guarded_server, tmp_path):
    hook, state = guarded_server
    libexec = tmp_path / "usr/local/libexec/sim-k3d"
    libexec.mkdir(parents=True)
    guard = hook.with_name("k3d-entrypoint-runtime-disk.sh")
    guard.rename(libexec / guard.name)
    # Relocate the node's absolute libexec path into this test filesystem.
    hook.write_text(hook.read_text().replace("/usr/local/libexec/sim-k3d/", str(libexec) + "/"))
    subprocess.run([hook, state], check=True)
    (state / "mount-failed").touch()
    result = subprocess.run([hook, state], capture_output=True, text=True)
    assert result.returncode and "mount, UUID or access differs" in result.stderr
