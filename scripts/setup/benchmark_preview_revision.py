"""Append verified static previews to a sealed v2 Benchmark geometry pack."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import re
import shutil

from local_platform.cluster_execution.artifacts import ordinary
from local_platform.benchmark_resources.files import MAX_BUNDLE, MAX_FILE, MAX_FILES, checked_path
from local_platform.benchmark_resources.geometry_pack import PACK, write_pack
from local_platform.benchmark_resources.published import FULL_SCHEMA, INDEX_BYTES


def append_previews(base, index_sha, pack_sha, additions, destination, *, original_sizes):
    """Commit a complete revision only after the base and all additions validate."""
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Preview revision requires a new or empty output directory")
    with TemporaryDirectory(dir=destination.parent) as temporary:
        work = Path(temporary) / "revision"
        work.mkdir()
        count = _build(base, index_sha, pack_sha, additions, work, original_sizes)
        work.replace(destination)
        return count


def _build(base, index_sha, pack_sha, additions, destination, original_sizes):
    index_bytes = (base / "catalog.json").read_bytes()
    if hashlib.sha256(index_bytes).hexdigest() != index_sha:
        raise ValueError("Base catalog digest differs")
    index = json.loads(index_bytes)
    if index["schema"] != FULL_SCHEMA:
        raise ValueError("Expected a sealed v2 catalog")
    indexed = "package_index" in index
    prior_packages = index["package_index"] if indexed else index["packages"]
    packages, sizes = {}, {}
    if not original_sizes or any(type(n) is not int or n <= 0 for n in original_sizes.values()):
        raise ValueError("Original visual sizes must be positive byte counts")
    reasons = {
        identifier: f"原模型可见文件合计 {size / 2**20:.1f} MiB，超过 128 MiB 展示上限。此条目仅供浏览目录和详情。"
        for identifier, size in original_sizes.items()
        if size > MAX_BUNDLE
    }
    assets = {a["id"]: a for a in index["assets"]}
    candidates = {a for a, row in assets.items() if row.get("preview_unavailable")}
    if not set(original_sizes) <= candidates:
        raise ValueError("Only restricted models can receive an updated reason")
    for source in sorted(additions.glob("*/package.json")):
        identifier = source.parent.name
        if identifier not in original_sizes or identifier in prior_packages:
            raise ValueError("Only previously restricted models can receive a visual copy")
        if identifier in reasons:
            continue
        package = json.loads(source.read_bytes())
        bundle = package["bundle"]
        files = bundle["files"]
        paths = {str(checked_path(f["path"])) for f in files}
        total = sum(f["size_bytes"] for f in files)
        formats = {".xml": {"xml", "mjcf"}, ".urdf": {"urdf"}, ".glb": {"glb"}}
        allowed = formats.get(PurePosixPath(bundle["entrypoint"]).suffix.lower(), set())
        if (
            bundle.get("format") not in allowed or bundle["entrypoint"] not in paths
            or len(paths) != len(files)
            or not 0 < len(files) <= MAX_FILES
            or not 0 < total == bundle["total_bytes"] <= MAX_BUNDLE
            or not bundle.get("limitations")
            or not bundle.get("preview_source", {}).get("entrypoint_sha256")
        ):
            raise ValueError("Incomplete or oversized visual copy")
        provenance = bundle["preview_source"]
        if not re.fullmatch("[0-9a-f]{64}", provenance["entrypoint_sha256"]) or any(
            PurePosixPath(k).is_absolute() or "\\" in k or not re.fullmatch("[0-9a-f]{64}", v)
            for k, v in provenance.get("visual_inputs", {}).items()
        ):
            raise ValueError("Expected relative source identifiers and SHA-256 digests")
        for f in files:
            size, sha = f["size_bytes"], f["sha256"]
            if not re.fullmatch("[0-9a-f]{64}", sha) or not 0 < size <= MAX_FILE or sizes.setdefault(sha, size) != size:
                raise ValueError("Inconsistent file size")
        packages[identifier] = package
        assets[identifier].pop("preview_unavailable")
        assets[identifier]["reference_unavailable"] = "此条目提供静态预览副本，自建场景引用仍需核验原生模型依赖。"
    if set(original_sizes) - reasons.keys() != packages.keys():
        raise ValueError("A model within the visual budget has no prepared package")
    for identifier, why in reasons.items():
        if not why.strip():
            raise ValueError("Empty model limitation")
        assets[identifier]["preview_unavailable"] = why
    if not packages and not reasons:
        raise ValueError("No new previews or size decisions")
    delta = destination / "delta.pack"
    new_sizes = {k: v for k, v in sizes.items() if k not in index["blob_offsets"]}
    for sha, size in sizes.items():
        if sha in index["blob_offsets"]:
            raw = ordinary(additions, "blobs/" + sha).read_bytes()
            if len(raw) != size or hashlib.sha256(raw).hexdigest() != sha:
                raise ValueError("Reused file differs from its sealed identity")
    offsets, entries, _ = write_pack(delta, additions, new_sizes, packages if indexed else {})
    if not indexed:
        prior_packages.update(packages)
    with (base / PACK).open("rb") as old, (destination / PACK).open("xb") as out:
        digest = hashlib.sha256()
        for chunk in iter(lambda: old.read(8 * 1024**2), b""):
            digest.update(chunk)
            out.write(chunk)
        if digest.hexdigest() != pack_sha:
            raise ValueError("Base geometry digest differs")
        start = out.tell()
        with delta.open("rb") as tail:
            shutil.copyfileobj(tail, out, 8 * 1024**2)
    for key, location in offsets.items():
        index["blob_offsets"][key] = (
            [start + location[0], *location[1:]] if isinstance(location, list) else start + location
        )
    for identifier, (offset, size, sha) in entries.items():
        index["package_index"][identifier] = [start + offset, size, sha]
    raw = json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > INDEX_BYTES:
        raise ValueError("Resulting catalog exceeds its read budget")
    (destination / "catalog.json").write_bytes(raw)
    delta.unlink()
    return len(packages)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("base", "additions", "destination", "original-sizes"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--pack-sha256", required=True)
    args = parser.parse_args()
    print(append_previews(args.base, args.index_sha256, args.pack_sha256, args.additions, args.destination,
                          original_sizes=json.loads(args.original_sizes.read_bytes())))
