"""Frozen data trees for the clean Aloha-AgileX serial evaluator."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json

from ..artifacts import ordinary, relative

LAYOUT = "robotwin-native/serial-easy-v4"
FULL_LAYOUT = "robotwin-native/serial-easy-hard-v4"
SOURCE = ".runtimes/sources/robotwin-source"
MOUNTS = {"embodiment": SOURCE + "/assets/embodiments/aloha-agilex", "objects": SOURCE + "/assets/objects"}
FULL_MOUNTS = {**MOUNTS, "background_texture": SOURCE + "/assets/background_texture"}
INDEX = "source-files.json"
INDEX_SHA256 = "4ce0da15c2e2a457d4ffff9d11a7b0e52af3278f8b731b194a37efcb483df045"
INVENTORIES = {
    LAYOUT: (MOUNTS, INDEX_SHA256),
    FULL_LAYOUT: (FULL_MOUNTS, "a422238cb669c699abfc00ce33036535a2ad456b351f5d6032b0fa71bd32f13d"),
}
PROTOCOL = "robotwin-serial-native.v4"


def registration(root, layout):
    protocol = json.loads(ordinary(root, "config/evaluation-protocols/" + PROTOCOL + ".json").read_bytes())
    runtime = json.loads(ordinary(root, "config/runtime-specs/robotwin/source.json").read_bytes())
    if (protocol["id"] != PROTOCOL or protocol["benchmark_id"] != "robotwin"
            or protocol["sources"][0]["revision"] != runtime["revision"]):
        raise ValueError("RoboTwin source differs from its registered serial protocol")
    return protocol, {**runtime, "layout": layout}


@contextmanager
def stream(root, name):
    area, path = relative(name).split("/", 1)
    directory = ordinary(root, FULL_MOUNTS[area])
    if area == "embodiment" and path in {"curobo_left.yml", "curobo_right.yml"}:
        template = ordinary(directory, path[:-4] + "_tmp.yml").read_text()
        target = "/app/" + SOURCE
        with BytesIO(template.replace("${ASSETS_PATH}", target).replace("$ASSETS_PATH", target).encode()) as f:
            yield f
    else:
        with ordinary(directory, path).open("rb") as f:
            yield f


def relocated_configs(files, read, runtime_root):
    """Derive deployment-local YAML only after authenticating the archived canonical bytes."""
    from pathlib import PurePosixPath
    canonical = "/app/" + SOURCE
    target = str(PurePosixPath(runtime_root) / SOURCE)
    adjusted = {}
    if target != canonical:
        for side in ("left", "right"):
            name = "embodiment/curobo_" + side + ".yml"
            raw = read(name, 1024**2)
            if sha256(raw).hexdigest() != files[name][1] or canonical.encode() not in raw:
                raise ValueError("RoboTwin YAML differs from the registered relocation source")
            adjusted[name] = raw.replace(canonical.encode(), target.encode())
    return adjusted


def index_bytes(root, layout):
    inventory = {}
    for area, rel in INVENTORIES[layout][0].items():
        directory = ordinary(root, rel)
        rows = []
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError("RoboTwin runtime assets cannot include links")
            if path.is_dir() or path.suffix.lower() in {".py", ".html"}:
                continue
            name = path.relative_to(directory).as_posix()
            with stream(root, area + "/" + name) as f:
                digest = sha256()
                size = 0
                while block := f.read(1024**2):
                    digest.update(block)
                    size += len(block)
            rows.append([name, size, digest.hexdigest()])
        inventory[area] = rows
    return json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()


def records(read, layout):
    raw = read(INDEX, 4 * 1024**2)
    checksum = INVENTORIES[layout][1]
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("RoboTwin simulator input inventory differs from " + layout)
    files = {INDEX: (len(raw), checksum)}
    for area, rows in json.loads(raw).items():
        for name, size, checksum in rows:
            files[area + "/" + relative(name)] = (size, checksum)
    return files
