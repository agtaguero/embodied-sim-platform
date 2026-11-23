"""Bound a replica's reconstructible object cache and pin files while consumers read them."""

from contextlib import contextmanager
import errno
import fcntl
import os
from pathlib import Path
import shutil
import tempfile
from uuid import UUID

from ..models import resource_quantity
from .materialize import materialize
from .repository import parse_ref


def cache_root(directory):
    return Path(os.environ.get("SIM_PLATFORM_OBJECT_CACHE_ROOT", Path(directory) / "object-cache"))


@contextmanager
def index_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def limits(root):
    # A standby may expose metrics before its first materialization creates the cache.
    path = Path(root).absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    total, _, free = shutil.disk_usage(path)
    capacity = int(os.environ.get("SIM_PLATFORM_OBJECT_CACHE_LIMIT_BYTES", total))
    if volume := os.environ.get("SIM_PLATFORM_OBJECT_CACHE_VOLUME_SIZE"):
        capacity = min(capacity, int(resource_quantity(volume)))
    high = int(os.environ.get("SIM_PLATFORM_OBJECT_CACHE_HIGH_PERCENT", 85))
    low = int(os.environ.get("SIM_PLATFORM_OBJECT_CACHE_LOW_PERCENT", 70))
    if capacity <= 0 or not 0 < low < high < 100:
        raise ValueError("Object cache limits require positive capacity and two ordered percentages below 100")
    return min(total, capacity) * low // 100, min(total, capacity) * high // 100, free


def identity(name):
    artifact, sep, revision = name.partition("@")
    try:
        if sep and str(UUID(artifact)) == artifact and 0 < int(revision) and str(int(revision)) == revision:
            return artifact, revision
    except ValueError:
        pass
    raise ValueError("Invalid managed object cache entry")


def entry_size(entry):
    size = int((entry / "size").read_text())
    if size < 0:
        raise ValueError("Invalid object cache reservation")
    return size


def create_entry(entry, size):
    temporary = Path(tempfile.mkdtemp(dir=entry.parent, prefix=".new-"))
    try:
        (temporary / "size").write_text(str(size))
        temporary.rename(entry)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def adopt_existing(root, entries):
    # Old replicas already used <artifact UUID>/<positive revision>. Only these directories are evictable.
    for series in root.iterdir():
        if series.name.startswith("."):
            continue
        if series.is_symlink() or not series.is_dir():
            raise ValueError("Unsafe object cache series")
        for version in series.iterdir():
            if version.name.startswith("."):
                continue
            name = series.name + "@" + version.name
            identity(name)
            entry = entries / name
            if version.is_symlink() or not version.is_dir():
                raise ValueError("Unsafe object cache revision")
            if not entry.exists():
                size = sum(f.stat().st_size for f in version.rglob("*") if not f.is_symlink() and f.is_file())
                create_entry(entry, size)


def release_space(root, entries, selected, incoming):
    low, high, free = limits(root)
    items = sorted((item for item in entries.iterdir() if not item.name.startswith(".")), key=lambda item: item.stat().st_mtime_ns)
    sizes = {item: entry_size(item) for item in items}
    used = sum(sizes.values())
    pending = 0
    for item, size in sizes.items():
        artifact, revision = identity(item.name)
        if not (root / artifact / revision).exists():
            pending += size
    if used + incoming <= high and pending + incoming <= free:
        return
    if incoming > high:
        raise OSError(errno.ENOSPC, "A verified object revision exceeds the replica cache high watermark")
    for item in items:
        if item == selected:
            continue
        with (item / "pin").open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            artifact, revision = identity(item.name)
            body = root / artifact / revision
            if body.exists():
                shutil.rmtree(body)
            else:
                pending -= sizes[item]
            shutil.rmtree(item)
            used -= sizes[item]
        free = shutil.disk_usage(root).free
        if used <= low and used + incoming <= high and pending + incoming <= free:
            return
    if used + incoming > high or pending + incoming > free:
        raise OSError(errno.ENOSPC, "Object cache capacity is held by live readers or pending transfers")


def pin_revision(store, root, project, ref, manifest, *, candidate=None):
    artifact, revision = parse_ref(ref, project)
    root = Path(root)
    body = root / artifact / str(revision)
    expected = sum(f["size_bytes"] for f in manifest["files"])
    with index_lock(root):
        entries = root / ".entries"
        if entries.is_symlink():
            raise ValueError("Unsafe cache index")
        entries.mkdir(mode=0o700, exist_ok=True)
        adopt_existing(root, entries)
        entry = entries / (artifact + "@" + str(revision))
        if entry.is_symlink():
            raise ValueError("Unsafe cache reservation")
        if not entry.exists():
            release_space(root, entries, entry, expected)
            create_entry(entry, expected)
        elif entry_size(entry) != expected:
            raise ValueError("Replica cache reservation differs from the immutable revision")
        elif not body.exists():
            release_space(root, entries, entry, 0)
        pin = (entry / "pin").open("a+b")
        fcntl.flock(pin, fcntl.LOCK_SH)
        os.utime(entry)
    try:
        # A second process requesting this revision waits for just this download. Other revisions can proceed.
        with (entry / "fetch").open("a+b") as building:
            fcntl.flock(building, fcntl.LOCK_EX)
            staging = entry / "staging"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir()
            try:
                materialize(store, project, ref, body, candidate=candidate, staging_parent=staging)
            finally:
                staging.rmdir()
        return body, pin
    except BaseException:
        pin.close()
        raise
