#!/usr/bin/env python3
"""Restore uv wheel-cache links expanded by copying; preview is the default.

Only byte-identical wheel/archive trees explicitly bound by uv .http/.rev metadata
qualify. Execute moves each redundant tree to a recoverable sibling backup before
linking. A separate commit-cleanup rechecks the link, retained bytes and backups
before deleting the enumerated backup files. No runtime or download is deleted.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import uuid


SCHEMA = "uv-cache-compaction.v1"
FIELDS = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_mode", "st_uid", "st_gid", "st_nlink", "st_blocks")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(path):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"Not a regular file: {path}")
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if any(getattr(opened, k) != getattr(before, k) for k in FIELDS):
            raise ValueError(f"File replaced while opening: {path}")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = path.lstat()
    if any(getattr(before, k) != getattr(after, k) for k in FIELDS):
        raise ValueError(f"File changed while hashing: {path}")
    return {**{k: getattr(after, k) for k in FIELDS}, "sha256": digest.hexdigest()}


def regular_directory(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected an absolute canonical directory")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        if not stat.S_ISDIR(current.lstat().st_mode):
            raise ValueError(f"Directory is missing or traverses a link: {current}")
    return path


@contextmanager
def directory_fd(path):
    """Open each directory component without following a replacement symlink."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected an absolute canonical directory")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def relative(root, name):
    value = PurePosixPath(name)
    if not name or value.is_absolute() or str(value) != name or any(p in (".", "..") for p in value.parts):
        raise ValueError("Expected a canonical relative path")
    return root.joinpath(*value.parts)


def decode_metadata(data):
    """Read the first bounded MessagePack object; .http has an opaque trailer."""
    offset = 0
    budget = 100000

    def take(count):
        nonlocal offset
        if count < 0 or offset + count > len(data):
            raise ValueError("Truncated uv metadata")
        value = data[offset:offset + count]
        offset += count
        return value

    def integer(size, signed=False):
        return int.from_bytes(take(size), "big", signed=signed)

    def read(depth=0):
        nonlocal budget
        budget -= 1
        if depth > 20 or budget < 0:
            raise ValueError("Unbounded uv metadata")
        code = integer(1)
        if code <= 0x7f:
            return code
        if code >= 0xe0:
            return code - 256
        if 0xa0 <= code <= 0xbf:
            return take(code & 31).decode("utf-8")
        if 0x90 <= code <= 0x9f:
            return [read(depth + 1) for _ in range(code & 15)]
        if 0x80 <= code <= 0x8f:
            return {read(depth + 1): read(depth + 1) for _ in range(code & 15)}
        if code in (0xc0, 0xc2, 0xc3):
            return {0xc0: None, 0xc2: False, 0xc3: True}[code]
        if code in (0xcc, 0xcd, 0xce, 0xcf, 0xd0, 0xd1, 0xd2, 0xd3):
            return integer(1 << ((code - 0xcc) % 4), signed=code >= 0xd0)
        if code in (0xc4, 0xc5, 0xc6, 0xd9, 0xda, 0xdb):
            sizes = {0xc4: 1, 0xc5: 2, 0xc6: 4, 0xd9: 1, 0xda: 2, 0xdb: 4}
            result = take(integer(sizes[code]))
            return result.decode("utf-8") if code >= 0xd9 else result
        if code in (0xdc, 0xdd):
            return [read(depth + 1) for _ in range(integer(2 if code == 0xdc else 4))]
        if code in (0xde, 0xdf):
            return {read(depth + 1): read(depth + 1) for _ in range(integer(2 if code == 0xde else 4))}
        if code in (0xca, 0xcb):
            return struct.unpack(">f" if code == 0xca else ">d", take(4 if code == 0xca else 8))[0]
        raise ValueError(f"Unsupported uv metadata type: {code}")

    return read()


def archive_id(path):
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Oversized uv metadata")
    value = decode_metadata(path.read_bytes())
    record = value if path.suffix == ".http" else value[1] if isinstance(value, list) and len(value) == 2 else None
    if not isinstance(record, dict) or not {"id", "filename", "hashes", "version", "size"}.issubset(record):
        raise ValueError("Unrecognized uv archive binding")
    identifier = record["id"]
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", identifier):
        raise ValueError("Invalid uv archive id")
    if not isinstance(record["filename"], str) or not record["filename"].endswith(".whl"):
        raise ValueError("Metadata is not a wheel archive")
    return identifier


def attested_fingerprint(path, expected):
    """Reuse the reviewed SHA only while every observed file identity field matches.

    Normal users cannot restore ctime after rewriting bytes, even when they put
    size and mtime back. We never refresh an expected fingerprint automatically.
    Host writer checks and no-follow mutation checks remain mandatory.
    """
    current = path.lstat()
    if not stat.S_ISREG(current.st_mode) or any(getattr(current, k) != expected[k] for k in FIELDS):
        raise ValueError(f"File changed after full SHA verification: {path}")
    return dict(expected)


def inventory(root, *, attested=None):
    regular_directory(root)
    known = None if attested is None else {entry["path"]: entry for entry in attested}
    entries = []
    for directory, folders, files in os.walk(root, followlinks=False):
        for name in sorted(folders + files):
            path = Path(directory) / name
            info = path.lstat()
            item = {"path": path.relative_to(root).as_posix(), "mode": stat.S_IMODE(info.st_mode),
                    "uid": info.st_uid, "gid": info.st_gid}
            if stat.S_ISREG(info.st_mode):
                if known is None:
                    checked = fingerprint(path)
                else:
                    previous = known.get(item["path"], {})
                    if previous.get("kind") != "file":
                        raise ValueError(f"File added or type changed after verification: {path}")
                    checked = attested_fingerprint(path, previous["fingerprint"])
                item.update(kind="file", fingerprint=checked)
            elif stat.S_ISDIR(info.st_mode):
                item.update(kind="directory", device=info.st_dev, inode=info.st_ino)
            elif stat.S_ISLNK(info.st_mode):
                item.update(kind="symlink", target=os.readlink(path), device=info.st_dev, inode=info.st_ino)
            else:
                raise ValueError(f"Special file in cache tree: {path}")
            entries.append(item)
    return sorted(entries, key=lambda item: item["path"])


def root_permissions(path):
    value = path.lstat()
    return {"mode": stat.S_IMODE(value.st_mode), "uid": value.st_uid, "gid": value.st_gid}


def contents(entries):
    result = []
    for entry in entries:
        item = {k: entry[k] for k in ("path", "kind", "mode", "uid", "gid")}
        if entry["kind"] == "file":
            item.update(size=entry["fingerprint"]["st_size"], sha256=entry["fingerprint"]["sha256"])
        elif entry["kind"] == "symlink":
            item["target"] = entry["target"]
        result.append(item)
    return result


def check_independent_trees(pair):
    inventories = [pair["source_inventory"], pair["retained_inventory"]]
    inodes = [{(item["fingerprint"]["st_dev"], item["fingerprint"]["st_ino"])
               for item in entries if item["kind"] == "file"} for entries in inventories]
    if inodes[0] & inodes[1]:
        raise ValueError("Source and retained trees share file inodes")
    if any(item["fingerprint"]["st_nlink"] != 1 for item in inventories[0] if item["kind"] == "file"):
        raise ValueError("Source has shared hardlinks; preserve installed-file identities")
    if contents(inventories[0]) != contents(inventories[1]):
        raise ValueError("Plan does not describe identical trees")


def make_plan(root):
    root = regular_directory(Path(root).absolute())
    pairs, skipped, seen = [], [], set()
    for cache in sorted((root / ".cache").glob("uv*")):
        if cache.is_symlink() or not cache.is_dir():
            continue
        wheel_root = cache / "wheels-v6"
        if not wheel_root.is_dir() or wheel_root.is_symlink():
            continue
        # Do not descend into expanded package trees: binding files are siblings.
        for directory, folders, files in os.walk(wheel_root, followlinks=False):
            metadata_files = [n for n in files if Path(n).suffix in (".http", ".rev")]
            bound_names = {str(Path(n).with_suffix("")) for n in metadata_files}
            folders[:] = [n for n in folders if n not in bound_names and not (Path(directory) / n).is_symlink()]
            for name in sorted(metadata_files):
                metadata = Path(directory) / name
                source = metadata.with_suffix("")
                if not source.is_dir() or source.is_symlink() or source in seen:
                    continue
                seen.add(source)
                try:
                    metadata_before = fingerprint(metadata)
                    retained = cache / "archive-v0" / archive_id(metadata)
                    regular_directory(source)
                    regular_directory(retained)
                    if root_permissions(source) != root_permissions(retained):
                        raise ValueError("Root directory permissions differ")
                    left, right = inventory(source), inventory(retained)
                    if any(e["fingerprint"]["st_nlink"] != 1 for e in left if e["kind"] == "file"):
                        raise ValueError("Source has shared hardlinks; preserve installed-file identities")
                    if contents(left) != contents(right):
                        raise ValueError("Tree names, types, permissions, symlinks or bytes differ")
                    if fingerprint(metadata) != metadata_before:
                        raise ValueError("Archive binding changed during inspection")
                    pairs.append({"source": str(source.relative_to(root)), "retain": str(retained.relative_to(root)),
                                  "metadata": str(metadata.relative_to(root)), "metadata_fingerprint": metadata_before,
                                  "root_permissions": root_permissions(source),
                                  "source_inventory": left, "retained_inventory": right,
                                  "allocated_bytes": sum(e["fingerprint"]["st_blocks"] * 512 for e in left if e["kind"] == "file"),
                                  "bytes": sum(e["fingerprint"]["st_size"] for e in left if e["kind"] == "file")})
                except (ValueError, OSError, UnicodeError, TypeError) as exc:
                    skipped.append({"source": str(source.relative_to(root)), "reason": str(exc)})
    return {"schema_version": SCHEMA, "root": str(root), "pairs": pairs, "skipped": skipped}


def check_pair(root, pair):
    source, retained = relative(root, pair["source"]), relative(root, pair["retain"])
    metadata = relative(root, pair["metadata"])
    parts = source.relative_to(root).parts
    if len(parts) < 5 or parts[0] != ".cache" or not parts[1].startswith("uv") or parts[2] != "wheels-v6":
        raise ValueError("Source is outside the uv wheel cache")
    if metadata.with_suffix("") != source or metadata.suffix not in (".http", ".rev"):
        raise ValueError("Source does not match metadata")
    if fingerprint(metadata) != pair["metadata_fingerprint"]:
        raise ValueError("Cache metadata changed")
    expected = root / ".cache" / parts[1] / "archive-v0" / archive_id(metadata)
    if expected != retained:
        raise ValueError("Retained path differs from uv metadata")
    return source, retained


def exited_process(entry):
    """Require disappearance, or two matching Linux zombie/dead snapshots."""
    try:
        first = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        if first[0] not in {"Z", "X", "x"}:
            return None
        second = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        if second[0] in {"Z", "X", "x"} and first[19] == second[19]:
            return {"state": second[0], "starttime_ticks": int(second[19]), "matching_terminal_reads": 2}
    except FileNotFoundError:
        if not entry.exists():
            return {"process_directory_absent": True}
    except (PermissionError, ValueError, IndexError):
        pass
    return None


def process_references(roots, proc=Path("/proc")):
    """Inspect this user's live processes, including mapped libraries and FDs.

    Callers must run on the host, not in a PID-isolated sandbox. Permission errors
    for this user's processes fail closed; other-user PIDs are reported separately.
    """
    roots = [str(p) for p in roots]
    try:
        pid1 = (proc / "1/comm").read_text().strip()
    except OSError:
        pid1 = "unavailable"
    matches, inaccessible, other_users, exited = [], [], [], []
    inaccessible_identities = {}
    exit_evidence = {}
    ancestors = {os.getpid()}
    pid = os.getpid()
    while pid > 1:
        try:
            line = (proc / str(pid) / "stat").read_text()
            pid = int(line.rsplit(")", 1)[1].split()[1])
            ancestors.add(pid)
        except (OSError, ValueError, IndexError):
            break
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) in ancestors:
            continue
        try:
            if entry.stat().st_uid != os.geteuid():
                other_users.append(int(entry.name))
                continue
            terminal = exited_process(entry)
            if terminal:
                exited.append(int(entry.name))
                exit_evidence[entry.name] = terminal
                continue
            values = []
            for name in ("cwd", "exe"):
                try:
                    values.append(os.readlink(entry / name))
                except FileNotFoundError:
                    pass
            for descriptor in (entry / "fd").iterdir():
                try:
                    values.append(os.readlink(descriptor))
                except FileNotFoundError:
                    pass
            values.extend(line.split(None, 5)[-1] for line in (entry / "maps").read_text().splitlines() if "/" in line)
            values.append((entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"))
            if any(root in value for root in roots for value in values):
                matches.append(int(entry.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            pid = int(entry.name)
            try:
                inaccessible_identities[str(pid)] = process_identity(pid, proc)
            except (OSError, ValueError, IndexError):
                pass
            # A short-lived process may disappear during an exec/exit permission
            # transition. Only observed absence permits this exception.
            terminal = exited_process(entry)
            if not terminal:
                inaccessible.append(pid)
            else:
                exited.append(pid)
                exit_evidence[entry.name] = terminal
    live_inaccessible = []
    for pid in inaccessible:
        entry = proc / str(pid)
        try:
            inaccessible_identities[str(pid)] = process_identity(pid, proc)
        except (OSError, ValueError, IndexError):
            pass
        terminal = exited_process(entry)
        if not terminal:
            live_inaccessible.append(pid)
        else:
            exited.append(pid)
            exit_evidence[str(pid)] = terminal
    return {"referencing_pids": sorted(matches),
            "other_user_pids": sorted(other_users), "pid1_name": pid1,
            "inaccessible_same_user_pids": sorted(live_inaccessible),
            "inaccessible_process_identities": inaccessible_identities,
            "transient_exited_pids": sorted(set(exited)),
            "transient_exit_evidence": exit_evidence,
            "host_init_visible": pid1 in {"systemd", "init"}}


def process_identity(pid, proc=Path("/proc")):
    entry = proc / str(pid)
    status = (entry / "stat").read_text().rsplit(")", 1)[1].split()
    command = (entry / "cmdline").read_bytes()
    return {"pid": int(pid), "uid": entry.stat().st_uid, "starttime_ticks": int(status[19]),
            "boot_id": (proc / "sys/kernel/random/boot_id").read_text().strip(),
            "comm": (entry / "comm").read_text().strip(),
            "cmdline": [part.decode(errors="replace") for part in command.rstrip(b"\0").split(b"\0")] if command else [],
            "cmdline_sha256": sha(command)}


def load_exemptions(path, expected_sha256):
    if path is None:
        if expected_sha256:
            raise ValueError("Exemption SHA requires an exemption file")
        return None
    raw = Path(path).read_bytes()
    if sha(raw) != expected_sha256:
        raise ValueError("Process exemptions require their explicitly reviewed SHA")
    value = json.loads(raw)
    if value.get("schema_version") != "uv-cache-process-exemptions.v1" or not isinstance(value.get("entries"), list):
        raise ValueError("Invalid process exemption schema")
    required = {"pid", "uid", "starttime_ticks", "boot_id", "comm", "cmdline", "cmdline_sha256"}
    seen = set()
    for entry in value["entries"]:
        identity = entry.get("identity", {})
        if set(identity) != required or not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            raise ValueError("Every process exemption needs a complete identity and audited reason")
        pid = identity["pid"]
        if type(pid) is not int or pid <= 1 or pid in seen or identity["uid"] != os.geteuid():
            raise ValueError("Invalid or repeated exemption PID/user")
        seen.add(pid)
    return {**value, "sha256": sha(raw)}


def require_idle(root, pairs, exemptions=None):
    roots = sorted({root / ".cache" / PurePosixPath(p["source"]).parts[1] for p in pairs})
    result = process_references(roots)
    if not result.get("host_init_visible"):
        raise ValueError("Host process inventory unavailable; run outside the PID-isolated sandbox")
    applied = []
    exempt = {entry["identity"]["pid"]: entry for entry in (exemptions or {}).get("entries", [])}
    remaining = []
    for pid in result["inaccessible_same_user_pids"]:
        entry = exempt.get(pid)
        if entry is None:
            remaining.append(pid)
            continue
        try:
            identity = process_identity(pid)
        except (OSError, ValueError, IndexError) as exc:
            raise ValueError(f"Cannot recheck audited process identity: {pid}") from exc
        if identity != entry["identity"]:
            raise ValueError(f"Audited process identity changed: {pid}")
        applied.append(entry)
    result["inaccessible_same_user_pids"] = remaining
    result["applied_process_exemptions"] = applied
    result["process_exemptions_sha256"] = (exemptions or {}).get("sha256")
    if result["referencing_pids"] or result["inaccessible_same_user_pids"]:
        raise ValueError("Cache may be in use: " + json.dumps(result))
    return result


def append(stream, value):
    stream.write(canonical(value).decode() + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def open_journal(path):
    regular_directory(path.parent)
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w")


@contextmanager
def mutation_lock(root):
    regular_directory(root / ".cache")
    descriptor = os.open(root / ".cache/.codex-uv-compaction.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another cache compaction owns this project") from exc
        yield
    finally:
        os.close(descriptor)


def execute(plan, plan_sha256, journal, *, exemptions=None):
    with mutation_lock(regular_directory(Path(plan["root"]))):
        return _execute(plan, plan_sha256, journal, exemptions)


def _execute(plan, plan_sha256, journal, exemptions):
    if plan.get("schema_version") != SCHEMA:
        raise ValueError("Unsupported compaction plan")
    root = regular_directory(Path(plan["root"]))
    pairs = plan["pairs"]
    sources = [p["source"] for p in pairs]
    if len(sources) != len(set(sources)):
        raise ValueError("Duplicate source in plan")
    check = require_idle(root, pairs, exemptions)
    # Bind the prior full SHA audit to the same unchanged files before mutation.
    for pair in pairs:
        source, retained = check_pair(root, pair)
        if root_permissions(source) != pair["root_permissions"] or root_permissions(retained) != pair["root_permissions"]:
            raise ValueError("Root directory permissions changed")
        if (inventory(source, attested=pair["source_inventory"]) != pair["source_inventory"]
                or inventory(retained, attested=pair["retained_inventory"]) != pair["retained_inventory"]):
            raise ValueError(f"Cache changed since plan: {source}")
        check_independent_trees(pair)
    with open_journal(Path(journal).absolute()) as stream:
        append(stream, {"event": "started", "plan_sha256": plan_sha256, "process_check": check})
        for pair in pairs:
            source, retained = check_pair(root, pair)
            require_idle(root, [pair], exemptions)
            if (inventory(source, attested=pair["source_inventory"]) != pair["source_inventory"]
                    or inventory(retained, attested=pair["retained_inventory"]) != pair["retained_inventory"]):
                raise ValueError(f"Cache changed before move: {source}")
            backup = source.with_name(source.name + ".codex-backup-" + uuid.uuid4().hex)
            target = os.path.relpath(retained, source.parent)
            append(stream, {"event": "move_intent", "source": pair["source"], "backup": str(backup.relative_to(root)), "target": target})
            with directory_fd(source.parent) as parent:
                original = os.stat(source.name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISDIR(original.st_mode):
                    raise ValueError("Source directory replaced before rename")
                os.rename(source.name, backup.name, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
                try:
                    os.symlink(target, source.name, dir_fd=parent)
                    os.fsync(parent)
                except BaseException:
                    try:
                        os.stat(source.name, dir_fd=parent, follow_symlinks=False)
                    except FileNotFoundError:
                        os.rename(backup.name, source.name, src_dir_fd=parent, dst_dir_fd=parent)
                        os.fsync(parent)
                    raise
            if source.resolve() != retained or inventory(retained, attested=pair["retained_inventory"]) != pair["retained_inventory"]:
                raise ValueError("Retained tree changed after linking; backup preserved")
            append(stream, {"event": "linked", "source": pair["source"], "backup": str(backup.relative_to(root)),
                            "target": target, "backup_device": original.st_dev, "backup_inode": original.st_ino})
        append(stream, {"event": "completed", "linked": len(pairs), "backups_retained": True})
    return {"linked": len(pairs), "backups_retained": True}


def cleanup(plan, plan_sha256, execution_journal, journal, *, exemptions=None):
    with mutation_lock(regular_directory(Path(plan["root"]))):
        return _cleanup(plan, plan_sha256, execution_journal, journal, exemptions)


def _cleanup(plan, plan_sha256, execution_journal, journal, exemptions):
    if plan.get("schema_version") != SCHEMA:
        raise ValueError("Unsupported compaction plan")
    root = regular_directory(Path(plan["root"]))
    records = [json.loads(line) for line in Path(execution_journal).read_text().splitlines()]
    if not records or records[0].get("plan_sha256") != plan_sha256 or records[-1].get("event") != "completed":
        raise ValueError("Execution journal does not show a completed matching plan")
    linked = {r["source"]: r for r in records if r.get("event") == "linked"}
    if set(linked) != {p["source"] for p in plan["pairs"]}:
        raise ValueError("Journal/plan pair mismatch")
    process_check = require_idle(root, plan["pairs"], exemptions)
    checked = []
    for pair in plan["pairs"]:
        check_independent_trees(pair)
        source, retained = check_pair(root, pair)
        record = linked[pair["source"]]
        backup = relative(root, record["backup"])
        if backup.parent != source.parent or not re.fullmatch(re.escape(source.name) + r"\.codex-backup-[0-9a-f]{32}", backup.name):
            raise ValueError("Unexpected backup path")
        backup_info = backup.lstat()
        if (backup_info.st_dev, backup_info.st_ino) != (record["backup_device"], record["backup_inode"]):
            raise ValueError("Backup root directory replaced")
        if not source.is_symlink() or os.readlink(source) != record["target"] or source.resolve() != retained:
            raise ValueError("Replacement link changed")
        if root_permissions(backup) != pair["root_permissions"] or root_permissions(retained) != pair["root_permissions"]:
            raise ValueError("Root directory permissions changed")
        if (inventory(backup, attested=pair["source_inventory"]) != pair["source_inventory"]
                or inventory(retained, attested=pair["retained_inventory"]) != pair["retained_inventory"]):
            raise ValueError("Backup or retained tree changed; no cleanup")
        checked.append((pair, source, retained, backup))
    removed = 0
    with open_journal(Path(journal).absolute()) as stream:
        append(stream, {"event": "started", "plan_sha256": plan_sha256, "process_check": process_check})
        for pair, source, retained, backup in checked:
            require_idle(root, [pair], exemptions)
            if (not source.is_symlink() or source.resolve() != retained
                    or inventory(retained, attested=pair["retained_inventory"]) != pair["retained_inventory"]):
                raise ValueError("Replacement changed before cleanup")
            if inventory(backup, attested=pair["source_inventory"]) != pair["source_inventory"]:
                raise ValueError("Backup changed before cleanup")
            # Every file and directory is enumerated; never recursive-rmtree.
            for item in reversed(pair["source_inventory"]):
                path = relative(backup, item["path"])
                if item["kind"] == "file":
                    if attested_fingerprint(path, item["fingerprint"]) != item["fingerprint"]:
                        raise ValueError("Backup file changed before unlink")
                elif item["kind"] == "symlink":
                    if not path.is_symlink() or os.readlink(path) != item["target"]:
                        raise ValueError("Backup symlink changed before unlink")
                elif not path.is_dir() or path.is_symlink() or path.stat().st_ino != item["inode"]:
                    raise ValueError("Backup directory changed before removal")
                with directory_fd(path.parent) as parent:
                    current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                    if item["kind"] == "file" and any(getattr(current, k) != item["fingerprint"][k] for k in FIELDS):
                        raise ValueError("Backup changed immediately before unlink")
                    if item["kind"] != "file" and (current.st_dev, current.st_ino) != (item["device"], item["inode"]):
                        raise ValueError("Backup entry replaced before removal")
                    append(stream, {"event": "delete_intent", "path": str(path.relative_to(root)), "kind": item["kind"]})
                    os.rmdir(path.name, dir_fd=parent) if item["kind"] == "directory" else os.unlink(path.name, dir_fd=parent)
                    os.fsync(parent)
                removed += 1
                append(stream, {"event": "deleted", "path": str(path.relative_to(root))})
            with directory_fd(backup.parent) as parent:
                current = os.stat(backup.name, dir_fd=parent, follow_symlinks=False)
                record = linked[pair["source"]]
                if (current.st_dev, current.st_ino) != (record["backup_device"], record["backup_inode"]):
                    raise ValueError("Backup root replaced before final removal")
                os.rmdir(backup.name, dir_fd=parent)
                os.fsync(parent)
        append(stream, {"event": "completed", "removed_entries": removed, "bytes": sum(p["bytes"] for p in plan["pairs"])})
    return {"removed_entries": removed, "bytes": sum(p["bytes"] for p in plan["pairs"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--plan", type=Path, required=True, help="New plan output for preview; existing reviewed plan for mutations")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--execute", action="store_true")
    modes.add_argument("--commit-cleanup", action="store_true")
    parser.add_argument("--expect-plan-sha256")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--execution-journal", type=Path)
    parser.add_argument("--process-exemptions", type=Path, help="Explicitly audited inaccessible host processes, bound to exact PID lifetime")
    parser.add_argument("--expect-process-exemptions-sha256")
    args = parser.parse_args()
    if args.execute or args.commit_cleanup:
        raw = args.plan.read_bytes()
        digest = sha(raw)
        if args.expect_plan_sha256 != digest or not args.journal:
            parser.error("Mutations require the reviewed plan SHA and a new journal")
        plan = json.loads(raw)
        exemptions = load_exemptions(args.process_exemptions, args.expect_process_exemptions_sha256)
        if args.execute:
            result = execute(plan, digest, args.journal, exemptions=exemptions)
        else:
            if not args.execution_journal:
                parser.error("Cleanup requires the completed execution journal")
            result = cleanup(plan, digest, args.execution_journal, args.journal, exemptions=exemptions)
    else:
        plan = make_plan(args.root)
        raw = canonical(plan) + b"\n"
        with args.plan.open("xb") as stream:
            stream.write(raw)
        digest = sha(raw)
        result = {"preview_only": True, "pairs": len(plan["pairs"]), "skipped": len(plan["skipped"]),
                  "bytes": sum(p["bytes"] for p in plan["pairs"])}
    print(json.dumps({**result, "plan_sha256": digest}, ensure_ascii=False))


if __name__ == "__main__":
    main()
