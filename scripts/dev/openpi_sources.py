"""Read the two distinct OpenPI source trees without importing or checking out either."""

from hashlib import sha256
import gzip
import io
import json
from pathlib import PurePosixPath
import re
import subprocess
import tarfile

if __package__:
    from . import build_capability_image as build
else:
    import build_capability_image as build


SPEC = build.ROOT / "config/runtime-specs"
BASE = SPEC / "policy-pi05"
FORK = SPEC / "policy-pi05-robocasa"
PROJECT_FILES = {"pyproject.toml", "uv.lock"}
MAX_REPACK = 8 * 1024**2
LOADER_PROTOCOL = "robocasa-target50-pretrain.v2"
SIMULATION_PROTOCOL = "robocasa-pretrain-default.v4"
ENTRY = "examples/robocasa/main.py"
FORK_LOCK = "policy-pi05-robocasa/image-fork.lock.json"


def _path(name):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name
            or "\\" in name or "\0" in name or ".git" in path.parts):
        raise ValueError("Invalid source inventory path")
    return name


def base_files(store, spec, *, build_files=None):
    """Check the registered runtime plus any separately pinned packaging files at the same commit."""
    commit = spec["revision"]
    if spec["repository"] != "https://github.com/Physical-Intelligence/openpi.git" or not re.fullmatch(
            "[a-f0-9]{40}", commit):
        raise ValueError("Invalid official OpenPI revision")
    repo = store.repository("openpi-source", commit)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], env=build.local_git_env())

    blobs = {}
    for record in git("ls-tree", "-rz", commit).split(b"\0")[:-1]:
        header, name = record.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        if mode in {"100644", "100755"} and kind == "blob":
            blobs[name.decode("utf-8")] = oid
    expected_files = dict(spec["files_sha256"])
    if not PROJECT_FILES <= expected_files.keys():
        raise ValueError("Missing registered OpenPI project files")
    for name, digest in (build_files or {}).items():
        if expected_files.setdefault(name, digest) != digest:
            raise ValueError("OpenPI packaging pin conflicts with the registered source: " + name)
    selected_names = PROJECT_FILES.union(build_files or {})
    selected = {}
    for name, expected in expected_files.items():
        if _path(name) not in blobs:
            raise ValueError("Missing regular OpenPI source file " + name)
        raw = git("cat-file", "blob", blobs[name])
        if sha256(raw).hexdigest() != expected:
            raise ValueError("OpenPI source digest mismatch for " + name)
        if name in selected_names:
            selected[name] = raw
    return selected


def fork_files(root, digest, spec, *, include=()):
    """A local repack has its own CAS digest. Only the registered file list proves content."""
    if (spec["schema"] != "robocasa-pi05-source.v1" or spec["repo"] != "https://github.com/robocasa-benchmark/openpi"
            or not re.fullmatch("[0-9a-f]{40}", spec["revision"])
            or not re.fullmatch("[0-9a-f]{64}", digest) or digest == spec["archive_sha256"]):
        raise ValueError("Require a distinct, pinned RoboCasa repack")
    items = spec["files"]
    identity = json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
    expected = {_path(item["path"]): item for item in items}
    selected_names = PROJECT_FILES.union(include)
    if (sha256(identity).hexdigest() != spec["content_sha256"] or len(expected) != len(items)
            or not selected_names <= expected.keys()):
        raise ValueError("Invalid RoboCasa source inventory")
    path = root / "blobs" / "sha256" / digest[:2] / digest
    if not path.is_file() or path.resolve() != path:
        raise ValueError("Missing regular RoboCasa repack in the local object store")
    with path.open("rb") as stream:
        data = stream.read(MAX_REPACK + 1)
    if len(data) > MAX_REPACK or sha256(data).hexdigest() != digest:
        raise ValueError("RoboCasa repack differs from the independent digest")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        tar = stream.read(MAX_REPACK + 1)
    if len(tar) > MAX_REPACK:
        raise ValueError("RoboCasa source tar exceeds the inspection budget")

    selected = {}
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as archive:
        for entry in archive:
            item = expected.pop(_path(entry.name), None)
            if (not item or entry.type not in {tarfile.REGTYPE, tarfile.AREGTYPE} or entry.sparse is not None
                    or entry.size != item["size"] or not 0 <= entry.size <= MAX_REPACK):
                raise ValueError("Unexpected, duplicate or invalid RoboCasa source entry")
            with archive.extractfile(entry) as stream:
                payload = stream.read()
            if sha256(payload).hexdigest() != item["sha256"]:
                raise ValueError("RoboCasa source digest mismatch for " + entry.name)
            if entry.name in selected_names:
                selected[entry.name] = payload
        if expected or any(tar[archive.offset:]):
            raise ValueError("Missing files or trailing entries in RoboCasa source")
    return selected


def original_receipt(path, checksum, spec):
    if not path.is_file() or path.absolute() != path.resolve() or path.stat().st_size > 4096:
        raise ValueError("Expected an ordinary, bounded original source receipt")
    raw = path.read_bytes()
    expected = {k: spec[k] for k in ("revision", "content_sha256", "archive_sha256")}
    expected.update(schema="robocasa-pi05-source-installation.v1", status="source_verified", model_ready=False)
    receipt = json.loads(raw)
    if sha256(raw).hexdigest() != checksum or receipt != expected or receipt["model_ready"] is not False:
        raise ValueError("Wrong original RoboCasa source receipt or digest")
    return raw


def write_fork(materials, files, original):
    root = materials / "sources/openpi-robocasa-source"
    root.mkdir()
    for name, payload in {**files, "installation.json": original}.items():
        # This frozen inventory includes dotfiles. Use the fork archive's canonical path rules.
        dest = root / _path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(payload)
    return root


def protocol_source(read, protocol, name):
    """Check the catalog pin before using an evaluator or simulator declaration in a source-only build."""
    prefix = "config/evaluation-protocols/"
    index = json.loads(read(prefix + "index.json"))
    entry, = (row for row in index["protocols"] if row["id"] == protocol)
    raw = read(prefix + protocol + ".json")
    data = json.loads(raw)
    if (entry["file"] != protocol + ".json" or sha256(raw).hexdigest() != entry["sha256"]
            or data["id"] != protocol or (protocol == SIMULATION_PROTOCOL and entry.get("retired"))):
        raise ValueError("RoboCasa protocol registration changed")
    record, = (s for s in data["sources"] if s["id"] == name)
    return record


def robocasa_fork_inputs(read, recipe):
    """Bind both image roles to the same independent repack and original receipt in the material store."""
    prefix = "config/runtime-specs/"
    raw = read(prefix + FORK_LOCK)
    lock = json.loads(raw)
    names = {"repack": "openpi-robocasa-repack.tar.gz", "receipt": "openpi-robocasa-installation.json"}
    if (recipe["openpi_fork"] != {"lock": "../" + FORK_LOCK, "lock_sha256": sha256(raw).hexdigest()}
            or set(lock) != {"schema", *names} or lock["schema"] != "sim-platform-robocasa-fork.v1"
            or recipe["build_inputs"] != [dict(filename=name, **lock[key]) for key, name in names.items()]):
        raise ValueError("RoboCasa fork inputs differ from the shared lock")
    for key, limit in (("repack", MAX_REPACK), ("receipt", 4096)):
        item = lock[key]
        if (set(item) != {"sha256", "bytes"} or not re.fullmatch("[0-9a-f]{64}", item["sha256"])
                or type(item["bytes"]) is not int or not 0 < item["bytes"] <= limit):
            raise ValueError("Invalid RoboCasa fork input")

    spec = json.loads(read(prefix + "policy-pi05-robocasa/source.json"))
    files = {_path(row["path"]): row["sha256"] for row in spec["files"]}
    if (len(files) != len(spec["files"]) or ENTRY not in files or lock["repack"]["sha256"] == spec["archive_sha256"]
            or not any(name.startswith("packages/openpi-client/src/") for name in files)):
        raise ValueError("Incomplete RoboCasa fork inventory or substituted upstream archive")
    for protocol in (LOADER_PROTOCOL, SIMULATION_PROTOCOL):
        source = protocol_source(read, protocol, "robocasa-openpi")
        selected = {row["path"]: row["sha256"] for row in source["files"]}
        if (source["revision"] != spec["revision"] or source["repository"] != spec["repo"]
                or len(selected) != len(source["files"]) or ENTRY not in selected
                or not selected.items() <= files.items()):
            raise ValueError("RoboCasa evaluator differs from its registered protocol")
    return {"files": len(files), "receipt_sha256": lock["receipt"]["sha256"], "repack_sha256": lock["repack"]["sha256"],
            "loader_protocol": LOADER_PROTOCOL, "evaluator_sha256": files[ENTRY],
            "upstream_archive_verified": False, "checkpoint_verified": False}


def stage_robocasa_fork(store, read, materials, recipe):
    proof = robocasa_fork_inputs(read, recipe)
    spec = json.loads(read("config/runtime-specs/policy-pi05-robocasa/source.json"))
    repack, receipt = (store.blob(entry["sha256"]) for entry in recipe["build_inputs"])
    if (repack.stat().st_size, receipt.stat().st_size) != tuple(row["bytes"] for row in recipe["build_inputs"]):
        raise ValueError("RoboCasa fork size differs from the shared lock")
    original = original_receipt(receipt, proof["receipt_sha256"], spec)
    names = {row["path"] for row in spec["files"]}
    files = fork_files(store.root, proof["repack_sha256"], spec, include=names)
    write_fork(materials, files, original)
    return proof
