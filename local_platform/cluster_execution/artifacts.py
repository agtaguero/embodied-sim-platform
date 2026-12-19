"""Content-bound inputs and attempt-private outputs for a remote worker.

Locations are explicit references in a new portable payload. This module never
rewrites historical absolute paths, qualification records, or their digests.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat


INPUT_SCHEMA = "sim-platform-inputs.v1"
PAYLOAD_SCHEMA = "sim-platform-portable-payload.v1"
BUNDLE_SCHEMA = "sim-platform-portable-payload.v2"
OBJECT_SCHEMA = "sim-platform-portable-payload.v3"
MANIFEST_FILE = "input-manifest.json"
MAX_MANIFEST_BYTES = 128 * 1024**2
OUTPUT_SCHEMA = "sim-platform-attempt-artifacts.v1"
MAX_FILES = 100_000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("Invalid attempt path component")
    return value


def relative(value, *, root=False):
    if root and value == ".":
        return value
    if (not isinstance(value, str) or not value or "\\" in value or "\x00" in value
            or PurePosixPath(value).is_absolute() or any(p in {"", ".", ".."} for p in value.split("/"))):
        raise ValueError("Artifact paths must be normalized relative POSIX paths")
    return value


def ordinary(root, name, *, exists=True):
    root = Path(root).absolute()
    target = root if name == "." else root / relative(name)
    # Inspect the lexical path, including the mount root, before resolving it.
    current = root
    if current.is_symlink():
        raise ValueError("Artifact roots must not be symbolic links")
    for component in target.relative_to(root).parts:
        current /= component
        if current.is_symlink():
            raise ValueError("Artifact paths must not contain symbolic links")
    if exists and not target.exists():
        raise ValueError("Missing artifact: " + name)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Artifact escapes its mount")
    return target


def _stamp(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Artifact must be an ordinary file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_stamp(path):
    return _stamp(Path(path).lstat())


@contextmanager
def open_stable_file(path, expected):
    """Check the open descriptor and the lexical path, including on a later transfer."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if _stamp(os.fstat(fd)) != expected:
            raise ValueError("Artifact changed before reading")
        yield stream
        if _stamp(os.fstat(fd)) != expected:
            raise ValueError("Artifact changed while reading")
    if file_stamp(path) != expected:
        raise ValueError("Artifact changed after reading")


def measure_file(path):
    before = Path(path).lstat()
    expected = _stamp(before)
    sha = hashlib.sha256()
    with open_stable_file(path, expected) as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
        size = stream.tell()
    if size != before.st_size:
        raise ValueError("Incomplete artifact read")
    return {"sha256": sha.hexdigest(), "size_bytes": size}, expected


def file_identity(path):
    return measure_file(path)[0]


@dataclass(frozen=True)
class LocalizedInputs:
    root: Path
    manifest: dict

    def path(self, name):
        relative(name, root=True)
        declared = {row["path"] for row in self.manifest["files"]}
        if name != "." and name not in declared and not any(p.startswith(name + "/") for p in declared):
            raise ValueError("Input reference is absent from the frozen manifest")
        return ordinary(self.root, name)

    @property
    def provenance(self):
        return {"schema": "sim-platform-localization.v1", "input_manifest_sha256": self.manifest["sha256"],
                "mount_root": str(self.root), "identity_kind": "content_sha256", "historical_qualification_reused": False}


def bundle_inputs(payload, directory):
    """Resolve the manifest and the data tree of current or previously submitted Jobs."""
    if payload["schema"] == PAYLOAD_SCHEMA:
        return payload["inputs"], directory
    if payload["schema"] not in {BUNDLE_SCHEMA, OBJECT_SCHEMA}:
        raise ValueError("Unsupported input bundle schema")
    descriptor = payload["inputs"]
    if (not isinstance(descriptor, dict) or set(descriptor) != {"path", "size_bytes", "sha256"}
            or descriptor["path"] != MANIFEST_FILE or type(descriptor["size_bytes"]) is not int
            or not 0 < descriptor["size_bytes"] <= MAX_MANIFEST_BYTES):
        raise ValueError("Invalid input manifest descriptor")
    path = ordinary(directory, MANIFEST_FILE)
    if not stat.S_ISREG(path.lstat().st_mode) or path.stat().st_size != descriptor["size_bytes"]:
        raise ValueError("Input manifest size or type differs")
    with path.open("rb") as stream:
        raw = stream.read(descriptor["size_bytes"] + 1)
    if len(raw) != descriptor["size_bytes"] or hashlib.sha256(raw).hexdigest() != descriptor["sha256"]:
        raise ValueError("Input manifest content differs from the submitted digest")
    return json.loads(raw), ordinary(directory, "files")


def localize_inputs(manifest, root):
    if not isinstance(manifest, dict) or set(manifest) != {"schema", "files", "sha256"} or manifest["schema"] != INPUT_SCHEMA:
        raise ValueError("A newly frozen portable input manifest is required")
    files = manifest["files"]
    if not isinstance(files, list) or len(files) > MAX_FILES or digest(files) != manifest["sha256"]:
        raise ValueError("Input manifest digest or file budget differs")
    root = ordinary(Path(root), ".")
    if not root.is_dir() or not os.statvfs(root).f_flag & os.ST_RDONLY:
        raise ValueError("Worker input mount must be read-only")
    declared = set()
    for row in files:
        if (not isinstance(row, dict) or set(row) != {"path", "sha256", "size_bytes"}
                or not isinstance(row["sha256"], str) or not _SHA.fullmatch(row["sha256"])
                or type(row["size_bytes"]) is not int or row["size_bytes"] < 0):
            raise ValueError("Invalid input artifact identity")
        name = relative(row["path"])
        if name in declared:
            raise ValueError("Duplicate input artifact")
        declared.add(name)
        if file_identity(ordinary(root, name)) != {key: row[key] for key in ("sha256", "size_bytes")}:
            raise ValueError("Input content differs from its frozen manifest: " + name)
    # A directory reference must not expose unbound files to an engine/importer.
    actual = set()
    for base, directories, names in os.walk(root, followlinks=False):
        for name in list(directories):
            if (Path(base) / name).is_symlink():
                raise ValueError("Input trees must not contain symbolic links")
        for name in names:
            path = Path(base) / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("Input trees must contain ordinary files")
            actual.add(path.relative_to(root).as_posix())
            if len(actual) > MAX_FILES:
                raise ValueError("Input tree exceeds its file budget")
    if actual != declared:
        raise ValueError("Input mount contains undeclared or missing files")
    return LocalizedInputs(root, manifest)


def prepare_output(root, scope, run_id, attempt_id, pod_uid):
    root = Path(root).absolute()
    root.mkdir(parents=True, exist_ok=True)
    relative_name = "/".join(identifier(v) for v in (scope, run_id, attempt_id, pod_uid))
    destination = ordinary(root, relative_name, exists=False)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(mode=0o700, exist_ok=False)
    return destination


def resolve_references(value, inputs, output, runtime_root):
    """Resolve only explicit references; reject a legacy absolute-path payload."""
    if isinstance(value, dict):
        if any(key in value for key in ("$input", "$output", "$runtime")):
            if len(value) != 1:
                raise ValueError("Artifact references cannot contain extra fields")
            key, name = next(iter(value.items()))
            relative(name, root=True)
            if key == "$input":
                return str(inputs.path(name))
            if key == "$runtime":
                # Image-owned virtualenv executables legitimately use symlinks.
                # Keep the lexical venv path while requiring the resolved bytes
                # to remain on an immutable mount. Input references stay stricter.
                path = Path(runtime_root) / name
                if not path.exists() or not os.statvfs(path.resolve()).f_flag & os.ST_RDONLY:
                    raise ValueError("Runtime references require immutable image files")
                return str(path)
            return str(ordinary(output, name, exists=False))
        return {key: resolve_references(item, inputs, output, runtime_root) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_references(item, inputs, output, runtime_root) for item in value]
    if isinstance(value, str) and value.startswith("/"):
        raise ValueError("Legacy absolute paths require a newly frozen portable plan")
    return value


def seal_outputs(directory, identity, *, max_bytes):
    """Describe private bytes only. The control plane owns final publication."""
    directory = Path(directory)
    files, total = [], 0
    for base, directories, names in os.walk(directory, followlinks=False):
        for name in list(directories):
            if (Path(base) / name).is_symlink():
                # Native engines create local asset links. They are never artifacts.
                directories.remove(name)
        for name in sorted(names):
            path = Path(base) / name
            if path.is_symlink():
                continue
            row = {"path": path.relative_to(directory).as_posix(), **file_identity(path)}
            total += row["size_bytes"]
            if total > max_bytes or len(files) >= MAX_FILES:
                raise ValueError("Attempt output exceeds its artifact budget")
            files.append(row)
    files.sort(key=lambda row: row["path"])
    value = {"schema": OUTPUT_SCHEMA, **identity, "files": files, "size_bytes": total}
    return {**value, "sha256": digest(value)}
