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


def test_unmounted_member_on_state_disk_cannot_start(guarded_server):
    hook, state = guarded_server
    mount_check = "k3d-entrypoint-runtime-disk.sh"
    source = Path(__file__).resolve().parents[2] / "config/kubernetes/k3d" / mount_check
    shutil.copy2(source, hook.parent / mount_check)
    result = subprocess.run([hook, state], capture_output=True)
    assert result.returncode != 0
