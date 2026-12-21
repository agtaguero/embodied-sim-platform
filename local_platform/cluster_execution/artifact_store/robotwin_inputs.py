"""Frozen data trees for the clean Aloha-AgileX serial evaluator."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json

from ..artifacts import ordinary, relative

LAYOUT = "robotwin-native/serial-easy-v4"
FULL_LAYOUT = "robotwin-native/serial-easy-hard-v4"
BUNDLE = LAYOUT + "-bundle"
FULL_BUNDLE = FULL_LAYOUT + "-bundle"
BUNDLES = {BUNDLE: LAYOUT, FULL_BUNDLE: FULL_LAYOUT}
SOURCE = ".runtimes/sources/robotwin-source"
MOUNTS = {"embodiment": SOURCE + "/assets/embodiments/aloha-agilex", "objects": SOURCE + "/assets/objects"}
FULL_MOUNTS = {**MOUNTS, "background_texture": SOURCE + "/assets/background_texture"}
INDEX = "source-files.json"
INDEX_SHA256 = "4ce0da15c2e2a457d4ffff9d11a7b0e52af3278f8b731b194a37efcb483df045"
INVENTORIES = {
    LAYOUT: (MOUNTS, INDEX_SHA256),
    FULL_LAYOUT: (FULL_MOUNTS, "a422238cb669c699abfc00ce33036535a2ad456b351f5d6032b0fa71bd32f13d"),
}
# Both independent layouts expose one read-only assets tree. The original
# scene indexes still authenticate the same geometry, objects and textures.
for bundle, original in BUNDLES.items():
    INVENTORIES[bundle] = ({"assets": SOURCE + "/assets"}, INVENTORIES[original][1])
PROTOCOL = "robotwin-serial-native.v4"
_ASSET_REVISION = b"3dc3b798668feb99ac61cc9086d84cbcc3d79186\n"
# Exact output of the pinned installer's write_status with or without backgrounds.
_COMPLETE = "cc31b4cbc4bd781cebeaea5b9f5f105799ac27d534f0c947a936a2efe4aea061"
_EASY = "a1890461b06c01f6c65f503d39e86122de223943d2397a809b106c2f3b3c3663"


def includes_hard(layout):
    return BUNDLES.get(layout, layout) == FULL_LAYOUT


def _receipts(read, layout):
    receipt = "assets/runtime-assets.json"
    raw = read(receipt, 4096)
    checksum = sha256(raw).hexdigest()
    if checksum != _COMPLETE and not (layout == BUNDLE and checksum == _EASY):
        raise ValueError("RoboTwin installation receipt differs from the registered archives or completion state")
    records = {receipt: (len(raw), checksum)}
    for area in ("embodiments", "objects", "background_texture"):
        if area == "background_texture" and not includes_hard(layout):
            continue
        marker = "assets/" + area + ".zip.revision"
        raw = read(marker, 128)
        if raw != _ASSET_REVISION:
            raise ValueError("RoboTwin installation revision differs: " + marker)
        records[marker] = (len(raw), sha256(raw).hexdigest())
    return records


def registration(root, layout):
    protocol = json.loads(ordinary(root, "config/evaluation-protocols/" + PROTOCOL + ".json").read_bytes())
    runtime = json.loads(ordinary(root, "config/runtime-specs/robotwin/source.json").read_bytes())
    if (protocol["id"] != PROTOCOL or protocol["benchmark_id"] != "robotwin"
            or protocol["sources"][0]["revision"] != runtime["revision"]):
        raise ValueError("RoboTwin source differs from its registered serial protocol")
    return protocol, {**runtime, "layout": layout}


def _canonical_config(template):
    target = "/app/" + SOURCE
    return template.decode().replace("${ASSETS_PATH}", target).replace("$ASSETS_PATH", target).encode()


@contextmanager
def stream(root, name):
    area, path = relative(name).split("/", 1)
    directory = ordinary(root, SOURCE + "/assets" if area == "assets" else FULL_MOUNTS[area])
    file = ordinary(directory, path)
    if not file.is_file():
        raise ValueError("Expected an ordinary RoboTwin input: " + name)
    if file.parent == root / MOUNTS["embodiment"] and file.name in {"curobo_left.yml", "curobo_right.yml"}:
        template = ordinary(directory, path[:-4] + "_tmp.yml")
        if not template.is_file() or template.stat().st_size > 1024**2:
            raise ValueError("Invalid RoboTwin YAML template")
        with BytesIO(_canonical_config(template.read_bytes())) as f:
            yield f
    else:
        with file.open("rb") as f:
            yield f


def relocated_configs(files, read, runtime_root, *, materialized=False):
    """Derive deployment-local YAML only after authenticating the archived canonical bytes."""
    from pathlib import PurePosixPath
    canonical = "/app/" + SOURCE
    target = str(PurePosixPath(runtime_root) / SOURCE)
    adjusted = {}
    if target == canonical and not materialized:
        return adjusted
    prefix = ("assets/embodiments/aloha-agilex" if "assets/runtime-assets.json" in files else "embodiment")
    for side in ("left", "right"):
        name = f"{prefix}/curobo_{side}.yml"
        if materialized:
            template = name[:-4] + "_tmp.yml"
            content = read(template, 1024**2)
            if sha256(content).hexdigest() != files[template][1]:
                raise ValueError("RoboTwin YAML template differs from the registered bytes")
            raw = _canonical_config(content)
        else:
            raw = read(name, 1024**2)
        if sha256(raw).hexdigest() != files[name][1] or canonical.encode() not in raw:
            raise ValueError("RoboTwin YAML differs from the registered relocation source")
        adjusted[name] = raw.replace(canonical.encode(), target.encode())
        if materialized and read(name, 1024**2) != adjusted[name]:
            raise ValueError("RoboTwin YAML does not match its runtime root")
    return adjusted


def index_bytes(root, layout):
    inventory = {}
    if layout in BUNDLES:
        # Reject missing installation evidence before streaming large, immutable trees.
        def read(name, limit):
            with stream(root, name) as src:
                return src.read(limit + 1)

        _receipts(read, layout)
    for area, rel in INVENTORIES[BUNDLES.get(layout, layout)][0].items():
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
    checksum = INVENTORIES[BUNDLES.get(layout, layout)][1]
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("RoboTwin simulator input inventory differs from " + layout)
    files = {INDEX: (len(raw), checksum)}
    if layout in BUNDLES:
        files.update(_receipts(read, layout))
    for area, rows in json.loads(raw).items():
        prefix = FULL_MOUNTS[area].removeprefix(SOURCE + "/") if layout in BUNDLES else area
        for name, size, checksum in rows:
            files[prefix + "/" + relative(name)] = (size, checksum)
    return files
