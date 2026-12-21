"""Verify offline Docker save archives of bound check pairs, without loading images."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile

if __package__:
    from . import build_staged_image as staged, local_image_store as store
else:
    import build_staged_image as staged
    import local_image_store as store


BLOCK = 1024 * 1024
BLOB = re.compile("blobs/sha256/[a-f0-9]{64}")
AUXILIARY = {"manifest.json", "index.json", "oci-layout", "repositories"}


@contextmanager
def _stream(path):
    with path.open("rb") as source:
        if path.suffix != ".zst":
            yield source
            return
        # Deliberately no automatic installation. The optional decoder receives only a local file.
        with subprocess.Popen(["zstd", "-qdc"], stdin=source, stdout=subprocess.PIPE) as child:
            try:
                yield child.stdout
            finally:
                child.stdout.close()
            if child.wait():
                raise ValueError("Cannot decompress the check archive")


def _stamp(path):
    s = store.ordinary(path).stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _metadata(data):
    return json.loads(data, object_pairs_hook=staged._unique)


def _read(stream, limit):
    """Only handle the regular files and directories emitted by the local Docker exporter."""
    sizes, small = {}, {}
    total = retained = 0

    def take(n):
        nonlocal total
        total += n
        if total > limit:
            raise ValueError("Check archive exceeds its expansion budget")
        data = stream.read(n)
        if len(data) != n:
            raise ValueError("Truncated check archive")
        return data

    expanded_size = None
    for _ in range(4096):
        header = take(512)
        if header == bytes(512):
            if expanded_size is not None or take(512) != bytes(512):
                raise ValueError("Missing archive terminator")
            while data := stream.read(BLOCK):
                total += len(data)
                if total > limit or data.strip(b"\0"):
                    raise ValueError("Unexpected data after the archive terminator")
            return sizes, small, total
        try:
            entry = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        except tarfile.HeaderError as exc:
            raise ValueError("Invalid check archive header") from exc
        name = entry.name
        if entry.type == tarfile.XHDTYPE:
            # Go's tar writer uses a local PAX size record for layers above the octal field limit.
            # Never apply path, link, sparse or inherited metadata from an archive.
            if expanded_size is not None or not 1 <= entry.size <= 64:
                raise ValueError("Invalid archive size header")
            data = take(entry.size)
            match = re.fullmatch(rb"([1-9][0-9]*) size=([1-9][0-9]{0,18})\n", data)
            if not match or int(match[1]) != len(data) or take(-len(data) % 512).strip(b"\0"):
                raise ValueError("Unsupported archive metadata")
            expanded_size = int(match[2])
            continue
        if expanded_size is not None:
            if not BLOB.fullmatch(name) or entry.size not in (0, expanded_size):
                raise ValueError("Archive size does not apply to the next blob")
            entry.size, expanded_size = expanded_size, None
        if entry.isdir() and name in {"blobs", "blobs/sha256"} and not entry.size:
            continue
        if (entry.type not in {tarfile.REGTYPE, tarfile.AREGTYPE} or entry.size < 0 or name in sizes
                or (name not in AUXILIARY and not BLOB.fullmatch(name))):
            raise ValueError("Unknown, repeated or unsafe check archive member")
        size = entry.size
        if name in AUXILIARY and size > store.release_oci.MAX_JSON:
            raise ValueError("Check archive JSON too large")
        h = hashlib.sha256()
        remaining = size
        while remaining:
            chunk = take(min(remaining, BLOCK))
            if remaining == size and (name in AUXILIARY or (size <= store.release_oci.MAX_JSON
                                                            and chunk.lstrip().startswith(b"{"))):
                retained += size
                if retained > 64 * BLOCK:
                    raise ValueError("Check archive metadata exceeds its budget")
                small[name] = bytearray()
            if name in small:
                small[name].extend(chunk)
            h.update(chunk)
            remaining -= len(chunk)
        if take(-size % 512).strip(b"\0"):
            raise ValueError("Invalid file padding")
        if name not in AUXILIARY and name != "blobs/sha256/" + h.hexdigest():
            raise ValueError("Recovered blob content differs from its digest")
        sizes[name] = size
    raise ValueError("Too many check archive members")


def _check(sizes, small, expected):
    def descriptor(item, kind):
        digest = item["digest"]
        path = "blobs/sha256/" + digest[7:]
        if (not store.DIGEST.fullmatch(digest) or item["mediaType"] != store.TYPE + kind
                or type(item["size"]) is not int or sizes.get(path) != item["size"]):
            raise ValueError("Invalid check archive descriptor")
        return path

    if _metadata(small["oci-layout"]) != {"imageLayoutVersion": "1.0.0"}:
        raise ValueError("Invalid archive layout")
    index = _metadata(small["index.json"])
    if index["schemaVersion"] != 2 or index["mediaType"] != store.TYPE + "index.v1+json":
        raise ValueError("Invalid archive index")
    indexed = {}
    for item in index["manifests"]:
        attrs = item["annotations"]
        tag = attrs["io.containerd.image.name"].removeprefix("docker.io/")
        if (tag in indexed or tag not in expected or attrs["org.opencontainers.image.ref.name"] != tag.partition(":")[2]):
            raise ValueError("Unexpected OCI check tag")
        doc = _metadata(small[descriptor(item, "manifest.v1+json")])
        if doc["schemaVersion"] != 2 or doc["mediaType"] != store.MEDIA["manifest"]:
            raise ValueError("Invalid archived image manifest")
        indexed[tag] = (descriptor(doc["config"], "config.v1+json"),
                        [descriptor(d, "layer.v1.tar") for d in doc["layers"]])
    found = {}
    for row in _metadata(small["manifest.json"]):
        tags, config, layers = row["RepoTags"], row["Config"], row["Layers"]
        if (not isinstance(tags, list) or len(tags) != 2 or len(set(tags)) != 2 or not layers
                or any(indexed.get(t) != (config, layers) or t in found for t in tags)):
            raise ValueError("Docker archive and OCI tag or layer mapping differ")
        first, second = (expected[t] for t in tags)
        if (first["build_check"]["namespace"] != second["build_check"]["namespace"]
                or first["build_check"]["layers_disabled"] == second["build_check"]["layers_disabled"]
                or first["role"] != second["role"] or first["local_id"] != second["local_id"]):
            raise ValueError("Expected one complete matching cold/warm check pair")
        data = small[config]
        _metadata(data)
        store.check_config(data, first, ["sha256:" + s.rsplit("/", 1)[1] for s in layers])
        found.update(dict.fromkeys(tags, first["local_id"]))
    if not found or found.keys() != indexed.keys():
        raise ValueError("Incomplete archived check index")
    return found


def verify(archives, receipts, pins):
    """Receipts have already passed the inventory, Git and ordinary-build comparison."""
    expected = {}
    for name, digest in receipts:
        record = staged.pinned(name, digest)
        if pins.get(record["local_tag"]) != digest:
            raise ValueError("Check receipt changed after pairing")
        if "build_check" in record:
            expected[record["local_tag"]] = record
    seen, results = {}, []
    for filename, digest, limit in archives:
        path = Path(filename)
        stamp = _stamp(path)
        if not re.fullmatch("[0-9a-f]{64}", digest) or store.digest_file(path) != "sha256:" + digest:
            raise ValueError("Check archive digest mismatch")
        with _stream(path) as stream:
            sizes, small, expanded = _read(stream, int(limit))
        try:
            found = _check(sizes, small, expected)
        except (KeyError, IndexError, TypeError, AttributeError, RecursionError) as exc:
            raise ValueError("Invalid or missing archived check metadata") from exc
        if stamp != _stamp(path) or seen.keys() & found.keys():
            raise ValueError("Check archive changed or a tag was backed up more than once")
        seen.update(found)
        results.append(dict(sha256=digest, bytes=stamp[2], expanded_bytes=expanded, bindings=found))
    return dict(archives=results, configs=len(set(seen.values())), tags=len(seen), missing_tags=sorted(expected.keys() - seen.keys()),
                restore_tested=False, loaded=False)
