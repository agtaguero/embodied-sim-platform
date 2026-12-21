"""Identity and location of the two external Isaac Sim extensions used by a paired Pod."""
import hashlib
import json
import os
from pathlib import Path
import stat

from ..native.input_identity import file_identity
from ..runtime_paths import runtime_env
from .contracts import regular_bytes

LOCK = "config/runtime-specs/robodojo/image-inputs/kit-extensions.lock.json"


def extension_directory(project):
    return runtime_env(project, "robodojo") / "lib/python3.11/site-packages/isaacsim/kit/data/Kit/Isaac-Sim/5.1/exts/3"


def _lock(code_root):
    return regular_bytes(Path(code_root) / LOCK, limit=128 * 1024)


def subpath(code_root):
    # Unrelated image revisions reuse the same published bytes.
    return "robodojo-kit/" + hashlib.sha256(_lock(code_root)).hexdigest() + "/3"


def _check_extension(directory, expected):
    # Match the sorted output inventory of prepare_robodojo_kit. A Pod needs
    # only the installed tree, never the six source packages or the installer.
    if directory.lstat().st_mode != stat.S_IFDIR | 0o755:
        raise ValueError("Kit extension must be an ordinary directory with its published mode")
    rows = []
    total = count = 0
    pending = [directory]
    while pending:
        with os.scandir(pending.pop()) as children:
            for child in children:
                path = Path(child.path)
                info = child.stat(follow_symlinks=False)
                row = {"path": path.relative_to(directory).as_posix(), "mode": stat.S_IMODE(info.st_mode)}
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    row.update(directory=True)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                    count += 1
                    if count > expected["files"] or total > expected["bytes"]:
                        raise ValueError("Kit extension exceeds its frozen inventory")
                    row.update(bytes=info.st_size, sha256=file_identity(path)["sha256"])
                else:
                    raise ValueError("Kit extensions cannot contain links or special files")
                rows.append(row)
                if len(rows) - count > expected["directories"]:
                    raise ValueError("Kit extension has extra directories")
    rows.sort(key=lambda row: row["path"])
    content = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    actual = dict(files=count, directories=len(rows) - count, bytes=total,
                  inventory_sha256=hashlib.sha256(content).hexdigest())
    if actual != expected:
        raise ValueError("Kit extension content or mode differs: " + directory.name)
    return actual


def verify_extensions(project, code_root):
    """Check the read-only mount before calling the policy in each new Pod."""
    raw = _lock(code_root)
    lock = json.loads(raw)
    pins = lock["extensions"]
    if lock["schema"] != "sim-platform-robodojo-kit.v1" or len(pins) != 2:
        raise ValueError("Unexpected RoboDojo Kit lock")
    root = extension_directory(project)
    try:
        if (root.resolve(strict=True) != root or not os.statvfs(root).f_flag & os.ST_RDONLY
                or {item.name for item in root.iterdir()} != set(pins)):
            raise ValueError("RoboDojo Kit requires its exact read-only extension directory")
        verified = {key: _check_extension(root / key, pin["output"]) for key, pin in pins.items()}
    except OSError as error:
        raise ValueError("Missing or unreadable RoboDojo Kit extensions at " + str(root)) from error
    return {"lock_sha256": hashlib.sha256(raw).hexdigest(), "extensions": verified}
