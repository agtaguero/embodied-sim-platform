"""Frozen data trees for the clean Aloha-AgileX serial evaluator."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json

from ..artifacts import ordinary, relative

LAYOUT = "robotwin-native/serial-easy-v4"
SOURCE = ".runtimes/sources/robotwin-source"
MOUNTS = {"embodiment": SOURCE + "/assets/embodiments/aloha-agilex", "objects": SOURCE + "/assets/objects"}
INDEX = "source-files.json"
INDEX_SHA256 = "4ce0da15c2e2a457d4ffff9d11a7b0e52af3278f8b731b194a37efcb483df045"
PROTOCOL = "robotwin-serial-native.v4"


def registration(root):
    protocol = json.loads(ordinary(root, "config/evaluation-protocols/" + PROTOCOL + ".json").read_bytes())
    runtime = json.loads(ordinary(root, "config/runtime-specs/robotwin/source.json").read_bytes())
    if (protocol["id"] != PROTOCOL or protocol["benchmark_id"] != "robotwin"
            or protocol["sources"][0]["revision"] != runtime["revision"]):
        raise ValueError("RoboTwin source differs from its registered serial protocol")
    return protocol, runtime


@contextmanager
def stream(root, name):
    area, path = relative(name).split("/", 1)
    directory = ordinary(root, MOUNTS[area])
    if area == "embodiment" and path in {"curobo_left.yml", "curobo_right.yml"}:
        template = ordinary(directory, path[:-4] + "_tmp.yml").read_text()
        target = "/app/" + SOURCE
        with BytesIO(template.replace("${ASSETS_PATH}", target).replace("$ASSETS_PATH", target).encode()) as f:
            yield f
    else:
        with ordinary(directory, path).open("rb") as f:
            yield f


def index_bytes(root):
    inventory = {}
    for area, rel in MOUNTS.items():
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


def records(read):
    raw = read(INDEX, 4 * 1024**2)
    if sha256(raw).hexdigest() != INDEX_SHA256:
        raise ValueError("RoboTwin simulator input inventory differs from the registered easy layout")
    files = {INDEX: (len(raw), INDEX_SHA256)}
    for area, rows in json.loads(raw).items():
        for name, size, checksum in rows:
            files[area + "/" + relative(name)] = (size, checksum)
    return files
