"""Filesystem identity of ordinary input trees verified against fixed content at publication."""
import hashlib
import json
import os
import stat

from .content import file_digest

SOURCE_RECEIPT = "verified-evaluation-source.json"


def input_tree_stamp(areas, *, include_content=False):
    checksum = hashlib.sha256()
    count = 0

    def visit(folder):
        nonlocal count
        with os.scandir(folder) as children:
            for child in sorted(children, key=lambda v: v.name):
                info = child.stat(follow_symlinks=False)
                if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    raise ValueError("Prepared inputs contain a nonordinary filesystem entry")
                checksum.update(os.fsencode(child.name) + b"\0")
                checksum.update(("%d:%d:%d:%d:%d\n" % (info.st_ino, info.st_mode, info.st_size,
                                info.st_mtime_ns, info.st_ctime_ns)).encode())
                if stat.S_ISDIR(info.st_mode):
                    visit(child.path)
                    checksum.update(b"/\0")
                else:
                    if include_content:
                        checksum.update(bytes.fromhex(file_digest(child.path)))
                    count += 1

    for area, path in areas:
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_dir():
                raise ValueError("Prepared input area is not an ordinary directory")
            checksum.update(area.encode())
            visit(path)
    return checksum.hexdigest(), count


def replica_seal(directory, area, binding, runtime_root):
    """Call at publication after verifying bytes, and on the read-only mount before each use."""
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("A published evaluation directory is missing or not ordinary")
    stamp, count = input_tree_stamp(((area, directory),), include_content=True)
    if not count:
        raise ValueError("A published evaluation directory is empty")
    identity = ["evaluation-input-replica.v2", area, binding, runtime_root, stamp, count]
    raw = json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()
