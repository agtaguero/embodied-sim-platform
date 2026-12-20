"""Verify a selected linux/amd64 base in the local materials store without importing it."""

import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import zlib

if __package__:
    from .release_oci import MAX_JSON, descriptor
    from .release_registry import DIGEST, INDEX, MANIFEST
else:
    from release_oci import MAX_JSON, descriptor
    from release_registry import DIGEST, INDEX, MANIFEST

CONFIG = {"application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json"}
LAYER = {"application/vnd.oci.image.layer.v1.tar+gzip", "application/vnd.docker.image.rootfs.diff.tar.gzip"}


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _digest(value):
    _require(DIGEST.fullmatch(value), "Invalid OCI digest")
    return value[7:]


def _file(path):
    _require(path == path.resolve() and path.is_file(), "Missing or indirect OCI file: " + path.name)
    return path


def _metadata(path):
    with _file(path).open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    _require(len(raw) <= MAX_JSON, "Oversized OCI metadata")
    return raw


def _read(path, digest=None):
    raw = _metadata(path)
    if digest is not None:
        _require(sha256(raw).hexdigest() == digest, "OCI metadata digest mismatch: " + digest)
    value = json.loads(raw)
    _require(isinstance(value, dict), "Expected an OCI JSON object")
    return value


def _descriptor(folder, entry, media_types):
    checksum = _digest(entry["digest"])
    path = _file(folder / "blobs/sha256" / checksum)
    _require(entry["mediaType"] in media_types, "Unexpected OCI media type")
    _require(type(entry["size"]) is int and entry["size"] == path.stat().st_size > 0,
             "OCI object size mismatch: " + checksum)
    return path, checksum


def _amd64(platform):
    return platform.get("os") == "linux" and platform.get("architecture") == "amd64" and "variant" not in platform


class _HashedReader:
    """Hash compressed bytes in the same pass used to read the uncompressed tar."""

    def __init__(self, stream):
        self.stream = stream
        self.digest = sha256()

    def read(self, size):
        block = self.stream.read(size)
        self.digest.update(block)
        return block


def _verify_layer(path, checksum, diff_id, remaining):
    # Equal-size rewrites can leave ctime unchanged within one filesystem tick.
    # Only the caller's per-reference grouping may skip work, never a stat cache.
    def stamp(st):
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns

    size = 0
    with path.open("rb") as stream:
        before = stamp(os.fstat(stream.fileno()))
        reader = _HashedReader(stream)
        if remaining is None:
            while reader.read(2**20):
                pass
        else:
            diff = sha256()
            try:
                with gzip.GzipFile(fileobj=reader, mode="rb") as layer:
                    while block := layer.read(min(2**20, remaining - size + 1)):
                        size += len(block)
                        _require(size <= remaining, "OCI expanded layers exceed per-image tar budget")
                        diff.update(block)
            except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
                raise ValueError("Invalid OCI gzip layer: " + checksum) from exc
            _require(size and "sha256:" + diff.hexdigest() == diff_id, "OCI diff ID mismatch: " + diff_id)
        _require(reader.digest.hexdigest() == checksum, "OCI layer digest mismatch: " + checksum)
        _require(before == stamp(os.fstat(stream.fileno())) == stamp(_file(path).stat()),
                 "OCI layer changed during verification")
    return size


def inspect_base(root: Path, reference, record, *, verify_layers=False, max_tar_bytes=None):
    """Follow a pinned raw index (or single manifest) to exactly one local platform image.

    Use verify_layers to hash compressed layers or max_tar_bytes to check both layers and diff IDs.
    Do not use labels, tags or the local index alone to infer the upstream digest.
    """
    if max_tar_bytes is not None:
        _require(type(max_tar_bytes) is int and max_tar_bytes > 0, "Expected a positive tar budget")
        verify_layers = True
    checksum = _digest(reference.partition("@")[2])
    batch = record["batch"]
    location = record["location"].split("/")
    _require(all(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]*", x) for x in [batch, *location]),
             "Invalid OCI layout path")
    folder = root / "manifests" / batch / Path(*location)
    upstream = _metadata(root / "blobs/sha256" / checksum[:2] / checksum)
    _require(_read(folder / "oci-layout")["imageLayoutVersion"] == "1.0.0", "Unexpected OCI layout version")
    index = _read(folder / "index.json")
    _require(index["schemaVersion"] == 2 and index["mediaType"] in INDEX and len(index["manifests"]) == 1,
             "Expected a single-platform OCI layout")
    entry = index["manifests"][0]
    _require(_amd64(entry["platform"]) and entry["digest"] == record["manifest"],
             "Wrong local platform or manifest")
    if entry["digest"] == "sha256:" + checksum:
        _require(sha256(upstream).hexdigest() == checksum, "Wrong upstream image manifest")
    else:
        selected = descriptor(upstream.decode("utf-8"), {"digest": "sha256:" + checksum}, "linux/amd64")
        _require(all(selected[k] == entry[k] for k in ("digest", "size", "mediaType", "platform")),
                 "Pinned index does not identify this linux/amd64 manifest")

    manifest = _read(*_descriptor(folder, entry, MANIFEST))
    _require(manifest["schemaVersion"] == 2 and manifest["mediaType"] == entry["mediaType"],
             "Unexpected platform manifest")
    config = _read(*_descriptor(folder, manifest["config"], CONFIG))
    _require(_amd64(config), "Wrong configuration platform")
    layers = manifest["layers"]
    diff_ids = config["rootfs"]["diff_ids"]
    _require(config["rootfs"]["type"] == "layers" and len(diff_ids) == len(layers) > 0
             and all(DIGEST.fullmatch(i) for i in diff_ids), "Inconsistent root filesystem descriptors")
    expanded = 0
    for layer, diff_id in zip(layers, diff_ids, strict=True):
        path, digest = _descriptor(folder, layer, LAYER)
        if verify_layers:
            remaining = None if max_tar_bytes is None else max_tar_bytes - expanded
            expanded += _verify_layer(path, digest, diff_id, remaining)
    return {
        "manifest": entry["digest"], "config": manifest["config"]["digest"], "layers": len(layers),
        "layer_bytes": sum(x["size"] for x in layers), "layer_digests_checked": verify_layers,
        "diff_ids_checked": max_tar_bytes is not None,
        "uncompressed_layer_bytes": expanded if max_tar_bytes is not None else None,
    }
