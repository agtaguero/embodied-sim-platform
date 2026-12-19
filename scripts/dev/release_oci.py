"""Verify a single-platform OCI tar against a registered upstream index. Never fetch or import images."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import tarfile

if __package__:
    from . import release_inventory as inventory
    from .release_registry import DIGEST, INDEX, MANIFEST
else:
    import release_inventory as inventory
    from release_registry import DIGEST, INDEX, MANIFEST


MAX_JSON = 4 * 1024 * 1024


def checksum(raw):
    return "sha256:" + sha256(raw).hexdigest()


def descriptor(index_text, recipe, platform):
    raw = index_text.encode("utf-8")
    if len(raw) > MAX_JSON or checksum(raw) != recipe["digest"]:
        raise ValueError("The original upstream index must match the registered digest")
    if not re.fullmatch(r"linux/[a-z0-9_]+(?:/[a-z0-9_.-]+)?", platform):
        raise ValueError("Expected linux/architecture with an optional variant")
    index = json.loads(raw)
    if index["schemaVersion"] != 2 or index["mediaType"] not in INDEX:
        raise ValueError("Expected an upstream image index")
    matches = []
    for item in index["manifests"]:
        obj = item.get("platform", {})
        if not isinstance(obj, dict) or not {"os", "architecture"} <= obj.keys():
            continue
        name = "/".join(obj[k] for k in ("os", "architecture", "variant") if k in obj)
        if name == platform and item["mediaType"] in MANIFEST:
            matches.append(item)
    if len(matches) != 1 or not DIGEST.fullmatch(matches[0]["digest"]):
        raise ValueError("Expected exactly one registered image for this platform")
    return matches[0]


def checked_receipt(receipt, recipe):
    if (set(receipt) != {"role", "upstream", "manifest_digest", "platform", "upstream_index"}
            or receipt["upstream"] != recipe["upstream"] + "@" + recipe["digest"]):
        raise ValueError("Expected an offline upstream platform receipt")
    selected = descriptor(receipt["upstream_index"], recipe, receipt["platform"])
    if receipt["manifest_digest"] != selected["digest"]:
        raise ValueError("The selected platform differs from the registered child manifest")
    return selected


def previous_index(receipt, recipe):
    """Recognize the previous source for retention only. Never authorizes a candidate."""
    if "upstream_index" not in receipt or "upstream" not in recipe:
        return False
    digest = checksum(receipt["upstream_index"].encode("utf-8"))
    if digest == recipe["digest"]:
        return False
    checked_receipt(receipt, {"upstream": recipe["upstream"], "digest": digest})
    return True


def check_site(site, receipt):
    """The original remote-copy policy and a local platform-only site are separate choices."""
    platforms = site.get("offlineUpstreamPlatforms")
    if platforms is None:
        if "upstream_index" in receipt:
            raise ValueError("Offline upstream staging requires a site platform selection")
        return
    if (site.get("upstreamPolicy") or not isinstance(platforms, dict) or "upstream_index" not in receipt
            or platforms.get(receipt["role"]) != receipt["platform"]):
        raise ValueError("Upstream receipt conflicts with the offline site policy")


class Archive:
    """Read the selected manifest and its blobs in place. Never extract a path from the tar."""

    url = None

    def __init__(self, archive, selected, source):
        self.source = source
        self.archive = archive
        self.members = {}
        for entry in archive:
            if (not entry.isreg() or entry.sparse is not None or entry.name in self.members or entry.size < 0
                    or len(self.members) >= 1024 or entry.name not in {"index.json", "oci-layout"}
                    and not re.fullmatch(r"blobs/sha256/[a-f0-9]{64}", entry.name)):
                raise ValueError("Expected unique regular files in a single-image OCI layout")
            self.members[entry.name] = entry
        if json.loads(self.metadata("oci-layout")).get("imageLayoutVersion") != "1.0.0":
            raise ValueError("Expected an OCI 1.0 image layout")
        index = json.loads(self.metadata("index.json"))
        items = index["manifests"]
        if (index["schemaVersion"] != 2 or len(items) != 1 or any(
                items[0][k] != selected[k] for k in ("digest", "size", "mediaType", "platform")
        )):
            raise ValueError("OCI archive does not contain the selected platform descriptor")
        self.digest = selected["digest"]
        self.media = selected["mediaType"]
        self.raw = self.read_object(selected)
        doc = json.loads(self.raw)
        if doc["schemaVersion"] != 2 or doc["mediaType"] != self.media or not isinstance(doc["layers"], list):
            raise ValueError("Invalid OCI image manifest")
        config = json.loads(self.read_object(doc["config"]))
        if any(config.get(k) != selected["platform"][k] for k in ("os", "architecture")):
            raise ValueError("Image configuration differs from the selected platform")
        if config.get("variant") and config["variant"] != selected["platform"].get("variant"):
            raise ValueError("Image variant differs from the selected platform")
        self.blobs = {}
        for item in [doc["config"], *doc["layers"]]:
            path = self.blob_name(item)
            self.blobs[item["digest"]] = path
        expected = {"oci-layout", "index.json", self.blob_name(selected), *self.blobs.values()}
        if self.members.keys() != expected:
            raise ValueError("Extra data in the single-platform OCI archive")

    def metadata(self, name):
        entry = self.members.get(name)
        if not entry or entry.size > MAX_JSON:
            raise ValueError("Missing or oversized OCI metadata")
        with self.archive.extractfile(entry) as stream:
            return stream.read()

    def blob_name(self, item):
        identity, size = item["digest"], item["size"]
        if (not DIGEST.fullmatch(identity) or type(size) is not int or size < 0 or item.get("urls")):
            raise ValueError("Expected a local content-addressed blob")
        path = "blobs/sha256/" + identity[7:]
        if path not in self.members or self.members[path].size != size:
            raise ValueError("Missing or truncated OCI archive blob")
        return path

    def read_object(self, item):
        raw = self.metadata(self.blob_name(item))
        if checksum(raw) != item["digest"]:
            raise ValueError("OCI metadata digest differs from its descriptor")
        return raw

    def manifest(self, repo, digest):
        if (repo, digest) != (self.source, self.digest):
            raise ValueError("Unregistered source or platform manifest")
        return self.digest, self.media, self.raw

    @contextmanager
    def open_blob(self, repo, digest, size):
        if repo != self.source or digest not in self.blobs or self.members[self.blobs[digest]].size != size:
            raise ValueError("Unregistered archive source or blob")
        with self.archive.extractfile(self.members[self.blobs[digest]]) as stream:
            yield stream

    def verify(self):
        for identity, path in self.blobs.items():
            hasher = sha256()
            with self.open_blob(self.source, identity, self.members[path].size) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(block)
            if identity != "sha256:" + hasher.hexdigest():
                raise ValueError("OCI blob digest differs from the registered image")


@contextmanager
def open_archive(path, receipt, recipe):
    selected = checked_receipt(receipt, recipe)
    path = Path(path).absolute()
    if not path.is_file() or path.resolve() != path:
        raise ValueError("Select an ordinary OCI tar without symlinks")
    try:
        with tarfile.open(path, "r:") as stream:
            yield Archive(stream, selected, recipe["upstream"])
    except tarfile.TarError as exc:
        raise ValueError("Unreadable uncompressed OCI tar") from exc


def inspect(role, recipe, index, archive, platform):
    if ("upstream" not in recipe or not index.is_file() or index.absolute() != index.resolve()
            or index.stat().st_size > MAX_JSON):
        raise ValueError("Select a registered upstream role and its original index")
    raw = index.read_bytes().decode("utf-8")
    selected = descriptor(raw, recipe, platform)
    receipt = {"role": role, "upstream": recipe["upstream"] + "@" + recipe["digest"],
               "platform": platform, "manifest_digest": selected["digest"], "upstream_index": raw}
    with open_archive(archive, receipt, recipe) as origin:
        origin.verify()
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--upstream-index", required=True, type=Path)
    parser.add_argument("--oci-archive", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    try:
        recipe = inventory.read(inventory.CATALOG)[args.role]
        result = inspect(args.role, recipe, args.upstream_index, args.oci_archive, args.platform)
        with args.receipt.open("x") as file:
            file.write(json.dumps(result, sort_keys=True) + "\n")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))
    print(result["role"], result["platform"], result["manifest_digest"])


if __name__ == "__main__":
    main()
