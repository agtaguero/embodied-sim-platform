"""Registered Visual Matching scene, robot and overlay data from ManiSkill2_real2sim."""
from hashlib import sha256
import json
from pathlib import Path

from ..artifacts import ordinary, relative

PROTOCOL = "simpler-visual-matching.v1"
LAYOUT = "simpler-native/visual-matching-v1"
SOURCE = ".runtimes/sources/simpler-source/ManiSkill2_real2sim"
MOUNTS = {"data": SOURCE + "/data", "assets": SOURCE + "/mani_skill2_real2sim/assets"}
# The pinned submodule tracks this texture as mode 100755. Its clean checkout
# check includes the owner executable bit, even though the simulator reads JPEG bytes.
EXECUTABLE_ASSETS = frozenset({"data/custom/models/blue_plastic_bottle/jasmine_tea_3.jpg.002.jpg"})
INDEX = "source-files.json"
INDEX_SHA256 = "9841976186fedf0291667a503854995acfe1f4c83a8453973b00a55e1fc2cc87"


def checkpoint_ids():
    root = Path(__file__).resolve().parents[3]
    specification = json.loads(ordinary(root, "config/runtime-specs/policy-octo/source.json").read_bytes())
    return tuple(item["id"] for item in specification["checkpoints"])


def registration(root):
    protocol = json.loads(ordinary(root, f"config/evaluation-protocols/{PROTOCOL}.json").read_bytes())
    runtime = json.loads(ordinary(root, "config/runtime-specs/simpler/source.json").read_bytes())
    revisions = {item["id"]: item["revision"] for item in protocol["sources"]}
    if revisions != {"simpler": runtime["revision"], "simpler_native": runtime["native_revision"]}:
        raise ValueError("Simpler source differs from its Visual Matching protocol")
    return protocol, runtime


def index_bytes(root):
    rows = []
    for area, mount in sorted(MOUNTS.items()):
        directory = ordinary(root, mount)
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError("Simpler native assets must be ordinary files")
            if path.is_file():
                with path.open("rb") as stream:
                    checksum = sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        checksum.update(block)
                rows.append([area + "/" + path.relative_to(directory).as_posix(), path.stat().st_size, checksum.hexdigest()])
    return json.dumps(rows, separators=(",", ":")).encode()


def records(read):
    raw = read(INDEX, 1024 * 1024)
    if sha256(raw).hexdigest() != INDEX_SHA256:
        raise ValueError("Simpler scene and robot assets differ from the registered inventory")
    return {INDEX: (len(raw), INDEX_SHA256),
            **{relative(name): (size, digest) for name, size, digest in json.loads(raw)}}
