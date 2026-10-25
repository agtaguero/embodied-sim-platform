#!/usr/bin/env python3
"""Prune explicitly reviewed validation files; preview is the default.

No directory discovery, recursive deletion, symlink traversal, or cache cleanup.
The caller must exclude active jobs and retain inputs for unfinished work.
Execution requires the SHA of the reviewed plan and an exclusive durable journal.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat


FIELDS = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")


def relative_name(value):
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or str(path) != value
            or any(part in (".", "..") for part in path.parts)):
        raise ValueError("Expected a canonical relative file path")
    return path


@contextmanager
def directory(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Directory must be absolute and canonical")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def fingerprint_fd(fd):
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Only regular files may be pruned or used as retained copies")
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while block := os.read(fd, 1024 * 1024):
        digest.update(block)
    after = os.fstat(fd)
    if any(getattr(before, k) != getattr(after, k) for k in FIELDS):
        raise ValueError("File changed while hashing")
    return {**{k: getattr(after, k) for k in FIELDS}, "sha256": digest.hexdigest()}


def fingerprint(path):
    path = Path(path)
    with directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            return fingerprint_fd(fd)
        finally:
            os.close(fd)


def verify_entry(root, entry):
    source = root / relative_name(entry["path"])
    actual = fingerprint(source)
    if actual != entry["fingerprint"]:
        raise ValueError("Stale deletion candidate: " + str(source))
    if entry["kind"] == "duplicate":
        keep = Path(entry["retain"])
        if not keep.is_absolute() or keep == source:
            raise ValueError("Retained copy must be a distinct absolute path")
        retained = fingerprint(keep)
        if (retained["sha256"], retained["st_size"]) != (actual["sha256"], actual["st_size"]):
            raise ValueError("Retained copy differs: " + str(keep))
    elif entry["kind"] != "obsolete":
        raise ValueError("Unknown cleanup kind")
    if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
        raise ValueError("Every deletion requires its reviewed retention decision")
    return actual


def validate_plan(plan):
    if plan.get("schema_version") != "validation-file-prune.v1":
        raise ValueError("Unsupported plan schema")
    root = Path(plan["root"])
    with directory(root):
        pass
    protected = [relative_name(p) for p in plan["protected"]]
    files = plan["files"]
    names = [relative_name(e["path"]) for e in files]
    if len(names) != len(set(names)):
        raise ValueError("Repeated deletion candidate")
    deletions = {root / p for p in names}
    for entry, name in zip(files, names):
        if any(name == p or p in name.parents for p in protected):
            raise ValueError("Candidate belongs to protected work: " + str(name))
        if entry.get("retain") and Path(entry["retain"]) in deletions:
            raise ValueError("Retained copy is also scheduled for deletion")
        verify_entry(root, entry)
    return root


def append_record(stream, record):
    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def execute(plan, journal):
    root = validate_plan(plan)  # Whole-plan preflight before any deletion.
    journal = Path(journal).absolute()
    # The journal is never overwritten and cannot be a deletion candidate.
    if journal.absolute() in {root / e["path"] for e in plan["files"]}:
        raise ValueError("Journal is a deletion candidate")
    removed = 0
    with directory(journal.parent) as journal_parent:
        fd = os.open(journal.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=journal_parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            append_record(stream, {"event": "started", "files": len(plan["files"])})
            os.fsync(journal_parent)  # Persist the new journal name before any unlink.
            for entry in plan["files"]:
                actual = verify_entry(root, entry)
                path = root / entry["path"]
                with directory(path.parent) as parent:
                    current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                    if any(getattr(current, k) != actual[k] for k in FIELDS):
                        raise ValueError("Candidate changed before unlink: " + str(path))
                    append_record(stream, {"event": "delete_intent", "path": str(path),
                                           "fingerprint": actual, "kind": entry["kind"],
                                           "retain": entry.get("retain"), "reason": entry["reason"]})
                    os.unlink(path.name, dir_fd=parent)
                    os.fsync(parent)
                    removed += 1
                    append_record(stream, {"event": "deleted", "path": str(path)})
            append_record(stream, {"event": "completed", "removed_files": removed})
    return removed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--expect-plan-sha256")
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    raw = args.plan.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    plan = json.loads(raw)
    if args.execute:
        if args.expect_plan_sha256 != digest or not args.journal:
            parser.error("Execution requires the reviewed plan SHA and a new journal path")
        result = {"removed_files": execute(plan, args.journal), "plan_sha256": digest}
    else:
        validate_plan(plan)
        result = {"preview_only": True, "files": len(plan["files"]), "plan_sha256": digest}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
