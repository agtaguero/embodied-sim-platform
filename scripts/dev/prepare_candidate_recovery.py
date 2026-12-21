"""Prepare and read back a local Docker load archive from a sealed build. Never invoke Docker."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from . import check_candidate_store as candidates, local_image_store as store, offline_docker
from .wheel_inputs import copy_digest


def readback(path, image, tag, expanded):
    """Read ordinary members only. Match the original configuration, layer order and single local tag."""
    config = image.config[7:] + ".json"
    layers = [f"{index}-{diff[7:]}/layer.tar" for index, diff in enumerate(image.diff_ids)]
    entries = {config: image.config, **dict(zip(layers, image.diff_ids, strict=True))}
    manifest = [{"Config": config, "Layers": layers, "RepoTags": [tag]}]
    total = 0
    with tarfile.open(path, "r|", bufsize=2**20) as archive:
        for member, name in zip(archive, [*entries, "manifest.json"], strict=True):
            if (member.name != name or not member.isreg() or member.sparse is not None
                    or member.size <= 0 or member.pax_headers):
                raise ValueError("Unexpected archive entry")
            with archive.extractfile(member) as source:
                if name == "manifest.json":
                    if member.size > 2**20 or json.loads(source.read()) != manifest:
                        raise ValueError("Recovery tag or ordered layer list changed")
                else:
                    if name != config:
                        total += member.size
                    if total > expanded or "sha256:" + copy_digest(source) != entries[name]:
                        raise ValueError("Recovery member digest or size changed")
    if total != expanded:
        raise ValueError("Unexpected expanded layer size")


def prepare(root, receipt_pair, scratch, limit, reserve, *, output=None):
    if (type(limit) is not int or limit <= 0 or type(reserve) is not int or reserve < 0
            or scratch != scratch.resolve() or not scratch.is_dir() or scratch.is_relative_to(root)):
        raise ValueError("Use separate absolute scratch storage with an expansion limit and reserve")
    if output is not None and (output.parent != scratch or output.suffix != ".tar"
                               or output.exists() or output.is_symlink()):
        raise ValueError("Select an unused .tar filename in the scratch directory")
    with store.budget.locked(root):
        group = candidates._group(root, [receipt_pair])
        receipt = candidates.staged.pinned(*receipt_pair)
        image = store.StoredImage(root, receipt).image
        tag = receipt["local_tag"]
        # The tar and at most one expanded layer coexist. Never count future tag removal as free space.
        overhead = len(image.config_bytes) + (len(image.layers) + 4) * 2048 + tarfile.RECORDSIZE
        if shutil.disk_usage(scratch).free < 2 * limit + overhead + reserve:
            raise ValueError("Insufficient temporary capacity for recovery")
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            path = Path(tmp) / "image.tar"
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as handle:
                expanded = offline_docker.write_tagged_archive(handle, image, tmp, limit, tag)
                handle.flush()
                os.fsync(handle.fileno())
            if path.stat().st_size > expanded + overhead or shutil.disk_usage(scratch).free < reserve:
                raise ValueError("Recovery exceeded the space budget")
            before = candidates._stamp(path)
            readback(path, image, tag, expanded)
            result = dict(schema="sim-platform-candidate-recovery.v1", local_tag=tag, role=receipt["role"],
                          source_commit=receipt["source_commit"], receipt_sha256=receipt_pair[1],
                          manifest=image.manifest, config=image.config, layers=len(image.layers),
                          expanded_bytes=expanded, archive_bytes=path.stat().st_size,
                          archive_sha256=store.digest_file(path)[7:], saved=output is not None, loaded=False,
                          deployed=False, deleted=False)
            if candidates._stamp(path) != before or group != candidates._group(root, [receipt_pair]):
                raise ValueError("Image or recovery archive changed during verification")
            if output is not None:
                os.link(path, output)
                directory = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--receipt", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--max-tar-bytes", type=int, required=True, help="Total uncompressed layer bytes")
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--output", type=Path, help="Retain one new local .tar in scratch; default is a rehearsal")
    args = parser.parse_args(argv)
    try:
        result = prepare(args.store, args.receipt, args.scratch_directory, args.max_tar_bytes, args.min_free_bytes,
                         output=args.output)
    except (ValueError, TypeError, KeyError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
