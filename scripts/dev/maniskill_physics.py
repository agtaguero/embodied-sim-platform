"""Package the registered PhysX library for offline ManiSkill builds."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tarfile
import tempfile


GENERATION = "config/runtime-specs/maniskill/generation-image-build.json"
EVALUATION = "config/runtime-specs/maniskill/image-build.json"
TARGETS = {
    "gen-maniskill": (GENERATION, "maniskill-generation"),
    "bench-maniskill": (EVALUATION, "maniskill-bench"),
    "policy-maniskill-torch": (EVALUATION, "maniskill-policy"),
}
LOCK = "config/runtime-specs/maniskill/ppo-checkpoints.json"
LIBRARY = ".runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so"
ARCHIVE = "maniskill-physx-linux-amd64.tar"
MEMBER = Path(LIBRARY).name


def identity(read):
    row = json.loads(read(LOCK)).get("physx_library")
    if (not isinstance(row, dict) or set(row) != {"path", "size_bytes", "sha256"}
            or row["path"] != LIBRARY or type(row["size_bytes"]) is not int or row["size_bytes"] <= 0
            or not isinstance(row["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", row["sha256"])):
        raise ValueError("Invalid registered ManiSkill PhysX library")
    return row


def _framing(size):
    # Exactly one ordinary USTAR member. Never honor paths, links or modes from a supplied tar.
    member = tarfile.TarInfo(MEMBER)
    member.mode, member.size = 0o444, size
    header = member.tobuf(tarfile.USTAR_FORMAT)
    padding = -size % tarfile.BLOCKSIZE + 2 * tarfile.BLOCKSIZE
    padding += -(len(header) + size + padding) % tarfile.RECORDSIZE
    return header, bytes(padding)


def _copy(source, destination, row):
    digest = sha256()
    remaining = row["size_bytes"]
    while remaining:
        data = source.read(min(remaining, 1024 * 1024))
        if not data:
            raise ValueError("Truncated PhysX library")
        digest.update(data)
        destination.write(data)
        remaining -= len(data)
    if digest.hexdigest() != row["sha256"]:
        raise ValueError("PhysX library digest mismatch")


def prepare(library, directory, row):
    if (not library.is_file() or library.is_symlink() or library.stat().st_size != row["size_bytes"]
            or directory.resolve() != directory.absolute()):
        raise ValueError("Expected an ordinary registered PhysX library and output directory")
    header, tail = _framing(row["size_bytes"])
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory) as archive:
        archive.write(header)
        with library.open("rb") as source:
            _copy(source, archive, row)
            if source.read(1):
                raise ValueError("Unexpected bytes after PhysX library")
        archive.write(tail)
        size = archive.tell()
        archive.seek(0)
        digest = sha256()
        for chunk in iter(lambda: archive.read(1024 * 1024), b""):
            digest.update(chunk)
        os.link(archive.name, directory / ARCHIVE)
    return {"filename": ARCHIVE, "bytes": size, "sha256": digest.hexdigest()}


def check_inputs(items):
    if len(items) != 1 or items[0]["filename"] != ARCHIVE:
        raise ValueError("Expected the single ManiSkill PhysX archive")


def stage(store, materials, items, read):
    # The caller already checked the outer hash and catalog entry. Bind the payload
    # to the runtime lock independently before putting it in the build context.
    check_inputs(items)
    row = identity(read)
    header, tail = _framing(row["size_bytes"])
    with store.blob(items[0]["sha256"]).open("rb") as source, tempfile.NamedTemporaryFile(dir=materials) as out:
        if source.read(len(header)) != header:
            raise ValueError("Invalid PhysX member")
        _copy(source, out, row)
        if source.read(len(tail) + 1) != tail:
            raise ValueError("Unexpected PhysX archive contents")
        out.flush()
        os.link(out.name, materials / MEMBER)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", required=True, type=Path)
    parser.add_argument("--output-directory", required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    print(json.dumps(prepare(args.library, args.output_directory, identity(lambda name: (root / name).read_bytes()))))


if __name__ == "__main__":
    main()
