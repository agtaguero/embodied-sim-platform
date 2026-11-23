"""Bound a replica's reconstructible object cache and pin files while consumers read them."""

from contextlib import contextmanager
import errno
import fcntl
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import UUID

from local_platform.execution_errors import ReplicaCacheStateError
from ..models import resource_quantity
from .materialize import materialize
from .repository import parse_ref

SERIES = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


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
    raise ReplicaCacheStateError("Invalid managed object cache entry")


def cache_counter(path):
    if path.parent.is_symlink() or path.is_symlink():
        raise ReplicaCacheStateError("Unsafe object cache reservation")
    try:
        value = int(path.read_text(encoding="ascii"))
    except ValueError as exc:
        raise ReplicaCacheStateError("Invalid object cache reservation") from exc
    if value < 0:
        raise ReplicaCacheStateError("Invalid object cache reservation")
    return value


def entry_size(entry):
    return cache_counter(entry / "size")


def allocated_bytes(path):
    """Allocated filesystem blocks, including directory entries, without following links."""
    def blocks(item):
        try:
            return item.lstat().st_blocks * 512
        except FileNotFoundError:
            return 0

    total = blocks(path)
    for parent, directories, files in os.walk(path, followlinks=False):
        total += sum(blocks(Path(parent) / name) for name in (*directories, *files))
    return total


def allocation_budget(files, block):
    """Peak space for the index, temporary tree, directories and block-rounded file data."""
    names = {Path("."): set()}
    data = 0
    for row in files:
        path = Path(row["path"])
        data += (row["size_bytes"] + block - 1) // block * block
        for child in (path, *path.parents):
            if child == Path("."):
                break
            names.setdefault(child.parent, set()).add(child.name)
    # An empty directory consumes a block on ext4. Include space for growing
    # directory entries and index records, even when the object files are tiny.
    directories = 0
    for children in names.values():
        entries = 64 + sum(32 + len(os.fsencode(child)) for child in children)
        directories += (entries + block - 1) // block * block
    return data + directories + 7 * block


def create_entry(entry, size, allocation):
    temporary = Path(tempfile.mkdtemp(dir=entry.parent, prefix=".new-"))
    try:
        (temporary / "size").write_text(str(size))
        (temporary / "allocation").write_text(str(allocation))
        temporary.rename(entry)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def adopt_existing(root, entries):
    # Old replicas already used <artifact UUID>/<positive revision>. Only these directories are evictable.
    for series in root.iterdir():
        if not SERIES.fullmatch(series.name):
            continue
        if series.is_symlink() or not series.is_dir():
            raise ReplicaCacheStateError("Unsafe object cache series")
        for version in series.iterdir():
            if not re.fullmatch(r"[1-9][0-9]*", version.name):
                continue
            name = series.name + "@" + version.name
            identity(name)
            entry = entries / name
            if version.is_symlink() or not version.is_dir():
                raise ReplicaCacheStateError("Unsafe object cache revision")
            if entry.is_symlink():
                raise ReplicaCacheStateError("Unsafe cache reservation")
            if not entry.exists():
                size = sum(f.stat().st_size for f in version.rglob("*") if not f.is_symlink() and f.is_file())
                block = os.statvfs(root).f_frsize
                create_entry(entry, size, max(size, allocated_bytes(version)) + 7 * block)


def recover_index(root, entries):
    # create_entry holds the directory lock through rename. A matching partial
    # with only writer-owned fields can no longer have a live creator.
    for partial in entries.glob(".new-*"):
        if (re.fullmatch(r"\.new-[a-z0-9_]{8}", partial.name) and not partial.is_symlink() and partial.is_dir()
                and all(p.name in {"size", "allocation"} and p.is_file() and not p.is_symlink() for p in partial.iterdir())):
            shutil.rmtree(partial)
    adopt_existing(root, entries)


def release_space(root, entries, selected, incoming, allocation):
    low, high, free = limits(root)
    items = sorted((item for item in entries.iterdir() if not item.name.startswith(".")), key=lambda item: item.stat().st_mtime_ns)
    sizes = {item: entry_size(item) for item in items}
    used = sum(sizes.values())
    plans, remaining = {}, {}
    block = os.statvfs(root).f_frsize
    volume = os.environ.get("SIM_PLATFORM_OBJECT_CACHE_VOLUME_SIZE")
    physical_limit = int(resource_quantity(volume)) if volume else None
    physical_high = physical_limit * int(os.environ.get("SIM_PLATFORM_OBJECT_CACHE_HIGH_PERCENT", 85)) // 100 if volume else None
    physical_low = physical_limit * int(os.environ.get("SIM_PLATFORM_OBJECT_CACHE_LOW_PERCENT", 70)) // 100 if volume else None
    fixed = (root.stat().st_blocks + entries.stat().st_blocks + root.parent.stat().st_blocks) * 512
    # A legacy temporary tree cannot be attributed to an active revision.
    # Charge its blocks without removing files that an older process may own.
    if volume:
        for series in root.iterdir():
            if not series.is_symlink() and SERIES.fullmatch(series.name):
                fixed += sum(allocated_bytes(partial) for partial in series.glob(".materialize-*")
                             if not partial.is_symlink())
    for item, size in sizes.items():
        artifact, revision = identity(item.name)
        body = root / artifact / revision
        record = item / "allocation"
        if body.parent.is_symlink() or body.is_symlink() or record.is_symlink():
            raise ReplicaCacheStateError("Unsafe object cache allocation")
        if record.exists():
            plan = cache_counter(record)
            if plan < size:
                # Older adoption recorded physical blocks alone. Repair only that
                # exact estimate for an intact, logically matching revision.
                if (not body.is_dir() or plan != allocated_bytes(body) + 7 * block
                        or size != sum(f.stat().st_size for f in body.rglob("*") if not f.is_symlink() and f.is_file())):
                    raise ReplicaCacheStateError("Invalid object cache allocation")
                plan = size + 7 * block
                with tempfile.NamedTemporaryFile(mode="w", dir=item, delete=False) as replacement:
                    replacement.write(str(plan))
                os.replace(replacement.name, record)
        else:
            # Indexes from older releases contain only logical byte counts.
            plan = max(size, allocated_bytes(body)) + allocated_bytes(item) + 7 * block
        plans[item] = plan
        remaining[item] = 0 if body.exists() else max(0, plan - allocated_bytes(item))
    reserved = fixed + sum(plans.values())
    pending = sum(remaining.values())

    def fits():
        return (used + incoming <= high and pending + allocation <= free
                and (physical_high is None or reserved + allocation <= physical_high))

    if fits():
        return
    if incoming > high or physical_high is not None and fixed + allocation > physical_high:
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
            if not any(other != item and other.name.startswith(artifact + "@") for other in plans):
                try:
                    body.parent.rmdir()
                except FileNotFoundError:
                    pass
                except OSError as error:
                    if error.errno != errno.ENOTEMPTY:
                        raise
            shutil.rmtree(item)
            used -= sizes[item]
            reserved -= plans.pop(item)
            pending -= remaining[item]
        free = shutil.disk_usage(root).free
        if used <= low and (physical_low is None or reserved <= physical_low) and fits():
            return
    if not fits():
        raise OSError(errno.ENOSPC, "Object cache capacity is held by live readers or pending transfers")


def pin_revision(store, root, project, ref, manifest, *, candidate=None):
    artifact, revision = parse_ref(ref, project)
    root = Path(root)
    body = root / artifact / str(revision)
    expected = sum(f["size_bytes"] for f in manifest["files"])
    with index_lock(root):
        entries = root / ".entries"
        if entries.is_symlink():
            raise ReplicaCacheStateError("Unsafe cache index")
        entries.mkdir(mode=0o700, exist_ok=True)
        entry = entries / (artifact + "@" + str(revision))
        if entry.is_symlink():
            raise ReplicaCacheStateError("Unsafe cache reservation")
        if not entry.exists():
            recover_index(root, entries)
        if not entry.exists():
            allocation = allocation_budget(manifest["files"], os.statvfs(root).f_frsize)
            release_space(root, entries, entry, expected, allocation)
            create_entry(entry, expected, allocation)
        elif entry_size(entry) != expected:
            raise ReplicaCacheStateError("Replica cache reservation differs from the immutable revision")
        elif not body.exists():
            release_space(root, entries, entry, 0, 0)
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
