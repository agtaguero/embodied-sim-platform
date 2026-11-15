"""Bounded JSON and atomic records shared by control services."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import tempfile
from datetime import datetime, timezone

def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def atomic_json(path, value):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(canonical(value))
    temp.replace(path)


def atomic_private_json(path, value):
    """Atomically write owner-only (0600) JSON, e.g. a policy bearer token."""
    path = Path(path)
    payload = canonical(value)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def bounded_json(path, maximum=1024 * 1024):
    with path.open("rb") as stream:
        value = stream.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError("JSON artifact exceeds its size budget")
    return json.loads(value)
