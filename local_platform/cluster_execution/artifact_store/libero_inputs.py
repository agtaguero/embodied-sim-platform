"""Immutable simulator inputs for registered LIBERO evaluations and demonstrations."""
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re

from ..artifacts import file_identity, ordinary, relative

PREFIX = "libero-suite/"
EVALUATION_PROTOCOL = "libero-vla-default.v1"
EVALUATION_LAYOUT = "libero-native/" + EVALUATION_PROTOCOL
INDEX = "source-files.json"
TREES = ("assets", "bddl_files", "init_files")
SOURCE_REGISTRY = "config/generation/libero-suite-sources.json"
RUNTIME = "config/runtime-specs/libero/source.json"
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def registration(root, name):
    runtime = json.loads(ordinary(root, RUNTIME).read_bytes())
    if name == EVALUATION_LAYOUT:
        protocol = json.loads(ordinary(root, "config/evaluation-protocols/" + EVALUATION_PROTOCOL + ".json").read_bytes())
        sources = protocol.get("sources", [])
        if (protocol.get("id") != EVALUATION_PROTOCOL or protocol.get("benchmark_id") != "libero"
                or not isinstance(sources, list) or len(sources) != 1
                or not isinstance(sources[0], dict) or sources[0].get("id") != "libero"
                or sources[0].get("revision") != runtime["revision"]
                or sources[0].get("repository") != runtime["repository"].removesuffix(".git")):
            raise ValueError("LIBERO evaluation requires its registered protocol and simulator revision")
        return protocol, runtime
    identifier = name.removeprefix(PREFIX)
    if not re.fullmatch(r"libero-suite-[a-z0-9]+(?:-[a-z0-9]+)*", identifier):
        raise ValueError("Invalid LIBERO demonstration layout")
    catalogue = json.loads(ordinary(root, SOURCE_REGISTRY).read_bytes())
    provider = json.loads(ordinary(root, "local_platform/generation/providers/libero_suite_source_replay.json").read_bytes())
    if (catalogue.get("schema_version") != "generation-official-sources.v1"
            or provider.get("schema_version") != "generation-provider.v1" or provider.get("resource_mode") != "cpu_shared"
            or provider.get("id") != "libero_suite_source_replay" or provider.get("module") != "source_replay_libero_suites"
            or not {SOURCE_REGISTRY, RUNTIME}.issubset(provider["sources"])):
        raise ValueError("The image does not register the LIBERO suite replay provider")
    sources = [row for row in catalogue["sources"] if row["id"] == identifier]
    if len(sources) != 1:
        raise ValueError("Unregistered LIBERO suite demonstration")
    source = sources[0]
    if (source.get("benchmark_id") != "libero" or source.get("archive") != "hdf5"
            or source.get("robot_id") != "Panda" or source.get("control_mode") != "OSC_POSE"
            or not SHA256.fullmatch(source["sha256"]) or not 0 < source["size_bytes"] < 4 * 1024**3
            or source["files"] != {"trajectory.h5": {"size_bytes": source["size_bytes"], "sha256": source["sha256"]}}):
        raise ValueError("Invalid registered LIBERO demonstration identity")
    return source, runtime


def mounts(source):
    identifier = relative(source["id"])
    trees = {area: ".runtimes/sources/libero-source/libero/libero/" + area for area in TREES}
    if identifier == EVALUATION_PROTOCOL:
        return trees
    if not re.fullmatch(r"libero-suite-[a-z0-9]+(?:-[a-z0-9]+)*", identifier):
        raise ValueError("Invalid LIBERO suite source ID")
    return {"demonstrations": ".local-data/source-replay/" + identifier, **trees}


def index_bytes(root, source, runtime):
    inventory = {}
    for area in TREES:
        original = ordinary(root, mounts(source)[area])
        rows = []
        total = 0
        for path in sorted(original.rglob("*")):
            if path.is_symlink():
                raise ValueError("Registered LIBERO source trees cannot include links")
            if path.is_dir():
                continue
            data = file_identity(path)
            total += data["size_bytes"]
            rows.append([path.relative_to(original).as_posix(), data["size_bytes"], data["sha256"]])
            if len(rows) > runtime[area]["files"] or total > runtime[area]["bytes"]:
                raise ValueError("LIBERO tree exceeds the pinned file or byte count: " + area)
        inventory[area] = rows
    return json.dumps(inventory, separators=(",", ":"), sort_keys=True).encode()


def records(source, runtime, read):
    raw = read(INDEX, 2 * 1024**2)
    inventory = json.loads(raw)
    if not isinstance(inventory, dict) or set(inventory) != set(TREES):
        raise ValueError("LIBERO native input index must cover all registered trees")
    files = {INDEX: (len(raw), sha256(raw).hexdigest())}
    for area in TREES:
        rows = inventory[area]
        expected = runtime[area]
        if not isinstance(rows, list) or len(rows) != expected["files"]:
            raise ValueError("LIBERO native tree differs from its registered file count: " + area)
        total = 0
        checksum = sha256()
        previous = ()
        for name, size, value in rows:
            parts = PurePosixPath(relative(name)).parts
            if parts <= previous or type(size) is not int or size < 0 or not SHA256.fullmatch(value):
                raise ValueError("Invalid or repeated LIBERO native input index member")
            previous = parts
            checksum.update(name.encode() + b"\0" + value.encode() + b"\n")
            total += size
            files[area + "/" + name] = (size, value)
        if checksum.hexdigest() != expected["sha256"] or total != expected["bytes"]:
            raise ValueError("LIBERO native tree differs from its registered bytes or digest: " + area)

    if source["id"] == EVALUATION_PROTOCOL:
        return files
    raw = read("demonstrations/manifest.json", 1024**2)
    manifest = json.loads(raw)
    if (set(manifest) != {"schema_version", "source", "episodes"} or manifest["schema_version"] != "generation-source.v1"
            or manifest["source"] != source or not isinstance(manifest["episodes"], list) or not manifest["episodes"]
            or any(set(row) != {"key", "steps"} or not re.fullmatch(r"demo_\d+", row["key"])
                   or type(row["steps"]) is not int or row["steps"] < 1 for row in manifest["episodes"])):
        raise ValueError("LIBERO episode manifest differs from its registered demonstration")
    if len({row["key"] for row in manifest["episodes"]}) != len(manifest["episodes"]):
        raise ValueError("Repeated episode in registered LIBERO demonstration")
    files["demonstrations/manifest.json"] = (len(raw), sha256(raw).hexdigest())
    files["demonstrations/trajectory.h5"] = (source["size_bytes"], source["sha256"])
    return files
