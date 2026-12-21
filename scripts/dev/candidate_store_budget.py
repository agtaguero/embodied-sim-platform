"""Account for the entire local OCI store without reading old layer payloads or removing anything."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

if __package__:
    from . import offline_oci
else:
    import offline_oci


MARKER = "sim-platform-candidate-store.v1"
LIMITS = {"max_unique_bytes", "max_layouts", "max_role_layouts", "max_role_unique_bytes"}
KEY = re.compile("[0-9a-f]{64}")


def validate(limits):
    if (not isinstance(limits, dict) or limits.keys() != LIMITS
            or any(type(v) is not int or v < 0 for v in limits.values())):
        raise ValueError("Supply all four store limits as nonnegative integers")
    return limits


def read_limits(pair):
    if pair is None:
        return None
    path, digest = Path(pair[0]), pair[1]
    if path != path.resolve() or not path.is_file():
        raise ValueError("Select an ordinary absolute store budget file")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536 or sha256(raw).hexdigest() != digest:
        raise ValueError("Check the store budget size and independent digest")

    def unique(entries):
        fields = dict(entries)
        if len(fields) != len(entries):
            raise ValueError("Duplicate store limit")
        return fields

    return validate(json.loads(raw, object_pairs_hook=unique))


@contextmanager
def locked(root, *, write=False):
    """Cooperating readers share the directory inode. Never create a lock file in an unrecognized store."""
    if root != root.resolve() or not root.is_dir():
        raise ValueError("Expected an absolute store directory without symlinks")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if write else fcntl.LOCK_SH))
        except BlockingIOError as exc:
            raise ValueError("Candidate store is busy") from exc
        if not os.path.samestat(root.lstat(), os.fstat(fd)):
            raise ValueError("Candidate store changed during locking")
        yield
    finally:
        os.close(fd)


def _directory(path):
    return stat.S_ISDIR(path.lstat().st_mode)


def _object(path):
    row = path.lstat()
    if not stat.S_ISREG(row.st_mode) or row.st_size <= 0:
        raise ValueError("Expected a nonempty regular OCI object")
    return row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns, row.st_ctime_ns


def _layout(root, path, objects):
    role, key = path.parent.name, path.name
    local = path / "blobs" / "sha256"
    if (not KEY.fullmatch(key) or not _directory(path)
            or {p.name for p in path.iterdir()} != {"oci-layout", "index.json", "blobs"}
            or not _directory(local.parent) or list(local.parent.iterdir()) != [local] or not _directory(local)):
        raise ValueError("Incomplete candidate layout")
    aliases = set()
    for entry in local.iterdir():
        if _object(entry) != objects.get(entry.name):
            raise ValueError("Detached candidate object")
        aliases.add(entry.name)
    digest = "sha256:" + key
    image = offline_oci.resolve_base(root, role + "@" + digest, {"batch": role, "location": key, "manifest": digest})
    expected = {key, image.config[7:], *(layer for _, layer in image.layers)}
    if aliases != expected:
        raise ValueError("Unexpected candidate layout members")
    return aliases, image.config


@dataclass
class Inventory:
    objects: dict
    layouts: dict
    incomplete: list
    configs: dict = field(default_factory=dict)

    def report(self, limits=None):
        by_role, manifests = defaultdict(set), defaultdict(list)
        for (role, digest), members in self.layouts.items():
            by_role[role].update(members)
            manifests[role].append("sha256:" + digest)
        orphan = sorted(self.objects.keys() - set().union(*by_role.values()))
        sizes = {k: row[2] for k, row in self.objects.items()}
        roles = {
            role: dict(layouts=len(manifests[role]), unique_objects=len(keys),
                       unique_bytes=sum(sizes[k] for k in keys))
            for role, keys in sorted(by_role.items())
        }
        blockers = []
        if self.incomplete:
            blockers.append("incomplete-store")
        if orphan:
            blockers.append("unreferenced-objects")
        total = sum(sizes.values())
        if limits is not None:
            validate(limits)
            if total > limits["max_unique_bytes"]:
                blockers.append("max_unique_bytes")
            if len(self.layouts) > limits["max_layouts"]:
                blockers.append("max_layouts")
            for role, counts in roles.items():
                for key in ("layouts", "unique_bytes"):
                    limit = "max_role_" + key
                    if counts[key] > limits[limit]:
                        blockers.append(limit + "/" + role)
        return dict(schema="sim-platform-candidate-inventory.v1", unique_objects=len(sizes), unique_bytes=total,
                    layouts=len(self.layouts), roles=roles, manifests={k: sorted(manifests[k]) for k in roles},
                    orphan_objects=orphan, orphan_bytes=sum(sizes[k] for k in orphan),
                    incomplete=self.incomplete, blockers=blockers, limits=limits, layer_digests_checked=False,
                    external_references_checked=False, deleted=False)

    def layout_demand(self, targets, limits):
        """One ordinary result per role. Matching the config cannot prove manifest reuse."""
        validate(limits)
        missing, possible, blocked = [], [], []
        for role, config in sorted(targets.items()):
            owned = [key for key in self.layouts if key[0] == role]
            if any(self.configs[key] == config for key in owned):
                possible.append(role)
                continue
            missing.append(role)
            if len(owned) >= limits["max_role_layouts"]:
                blocked.append("max_role_layouts/" + role)
        minimum = len(self.layouts) + len(missing)
        if missing and minimum > limits["max_layouts"]:
            blocked.insert(0, "max_layouts")
        return dict(missing_roles=missing, possible_reuse=possible, minimum_new_layouts=len(missing),
                    minimum_total_layouts=minimum, blockers=blocked, manifest_reuse_verified=False,
                    additional_bytes_verified=False)

    def check_layout_room(self, role, local_id, limits):
        """Avoid an export when even a completely deduplicated layout cannot fit."""
        if limits is not None:
            blockers = self.layout_demand({role: local_id}, limits)["blockers"]
            if blockers:
                raise ValueError("Candidate store budget exceeded: " + ", ".join(blockers))

    def admit(self, role, selected, files, limits):
        """Only a new layout can increase usage. Existing storage remains readable under lower limits."""
        target = (role, selected["digest"][7:])
        if target in self.layouts or limits is None:
            return
        projected = dict(self.objects)
        for digest, path in files.items():
            projected.setdefault(digest[7:], _object(path))
        layouts = {**self.layouts, target: {k[7:] for k in files}}
        blocked = Inventory(projected, layouts, []).report(limits)["blockers"]
        if blocked:
            raise ValueError("Candidate store budget exceeded: " + ", ".join(blocked))


def _objects(root, incomplete):
    objects = {}
    seen = set()
    folder = root / "blobs/sha256"
    if not _directory(folder.parent):
        incomplete.append("blobs")
        return objects
    children = set(folder.parent.iterdir())
    incomplete.extend(str(p.relative_to(root)) for p in children - {folder})
    if folder not in children or not _directory(folder):
        incomplete.append("blobs/sha256")
        return objects
    for bucket in sorted(folder.iterdir()):
        if not re.fullmatch("[0-9a-f]{2}", bucket.name) or not _directory(bucket):
            incomplete.append(str(bucket.relative_to(root)))
            continue
        for path in sorted(bucket.iterdir()):
            try:
                stamp = _object(path)
                if not KEY.fullmatch(path.name) or bucket.name != path.name[:2] or stamp[:2] in seen:
                    raise ValueError("Unexpected candidate object")
                seen.add(stamp[:2])
                objects[path.name] = stamp
            except ValueError:
                incomplete.append(str(path.relative_to(root)))
    return objects


def scan(root, *, pending=None):
    """Called under the store lock. Unknown entries are reported without traversing them."""
    entries = {p.name: p for p in root.iterdir() if p != pending and p.name != MARKER}
    incomplete = list(entries.keys() - {"blobs", "manifests"})
    objects = _objects(root, incomplete) if "blobs" in entries else {}
    layouts, configs = {}, {}
    if "manifests" in entries:
        if not _directory(entries["manifests"]):
            incomplete.append("manifests")
        else:
            for role in entries["manifests"].iterdir():
                if not re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", role.name) or not _directory(role):
                    incomplete.append(str(role.relative_to(root)))
                    continue
                for path in role.iterdir():
                    try:
                        key = role.name, path.name
                        layouts[key], configs[key] = _layout(root, path, objects)
                    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
                        incomplete.append(str(path.relative_to(root)))
    return Inventory(objects, layouts, sorted(incomplete), configs)
