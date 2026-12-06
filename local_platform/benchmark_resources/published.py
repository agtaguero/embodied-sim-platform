"""Project-local, immutable benchmark catalogues and their exact object versions."""
import json
from pathlib import Path
import re
from urllib.parse import urlencode

from fastapi import HTTPException

from ..cluster_execution.artifact_store.sealed_files import SealedFiles
from .catalog import BENCHMARKS
from .files import MAX_BUNDLE, MAX_FILE, MAX_FILES, checked_path
from .geometry_pack import GeometryPack, TRANSFER_PART_BYTES

SCHEMA = "benchmark-asset-catalog.v1"
FULL_SCHEMA = "benchmark-asset-catalog.v2"
INDEX_BYTES = 32 * 1024**2
PREPARED_INDEX_BYTES = 160 * 1024**2


class PublishedCatalogs:
    def __init__(self, store, settings):
        self.store = store
        self.refs = json.loads(Path(settings).read_bytes())
        if not isinstance(self.refs, dict) or not self.refs or not self.refs.keys() <= BENCHMARKS.keys():
            raise ValueError("Expected benchmark names and fixed project-local catalogue references")

    def load(self, benchmark):
        ref = self.refs.get(benchmark)
        if ref is None:
            raise HTTPException(404, "此项目尚未发布该基准的资产目录")
        from ..cluster_execution.models import AttemptConflict
        try:
            manifest = self.store.resolve("default", ref)
        except (ValueError, KeyError, AttemptConflict) as exc:
            raise HTTPException(503, "此基准发布的目录引用不可用") from exc
        sealed = SealedFiles(self.store.objects, manifest["files"])
        index = json.loads(sealed.read("catalog.json", INDEX_BYTES))
        if index.get("schema") not in {SCHEMA, FULL_SCHEMA} or index.get("benchmark") != benchmark:
            raise ValueError("Published catalogue does not match the requested benchmark")
        if index["schema"] == FULL_SCHEMA:
            index["geometry"] = GeometryPack(sealed, index["blob_offsets"], index.get("package_index"))
        return {**index, "sealed": sealed, "catalog_ref": ref}

    @staticmethod
    def package(catalog, identifier):
        if "package_index" in catalog:
            return catalog["geometry"].package(identifier)
        return catalog["packages"][identifier]

    @staticmethod
    def blob(catalog, row, *, read):
        sha, size = row["sha256"], row["size_bytes"]
        if not re.fullmatch("[0-9a-f]{64}", sha) or type(size) is not int or not 0 <= size <= MAX_FILE:
            raise ValueError("Invalid published file identity or size")
        sealed = catalog["sealed"]
        if catalog["schema"] == FULL_SCHEMA:
            return catalog["geometry"].blob(sha, size, read=read)
        else:
            member = "blobs/" + sha
            stored = sealed.row(member)
            if stored["size_bytes"] != size or stored["sha256"] != sha:
                raise ValueError("Published asset differs from its sealed file manifest")
            if read:
                return sealed.read(member, MAX_FILE)

    @classmethod
    def bundle(cls, catalog, package, url, contents=None):
        rows = package["files"]
        if len(rows) > MAX_FILES or sum(row["size_bytes"] for row in rows) > MAX_BUNDLE:
            raise ValueError("Published visual dependencies exceed the bundle budget")
        result = []
        for row in rows:
            checked_path(row["path"])
            file = {**row, "url": url + "?" + urlencode({"path": row["path"], "sha256": row["sha256"]})}
            if url and contents is None and catalog["schema"] == FULL_SCHEMA:
                member = catalog["geometry"].member(row["sha256"], row["size_bytes"])
                file["transfer"] = {"encoding": member.encoding, "size_bytes": member.size_bytes,
                                    "sha256": member.sha256, "part_bytes": TRANSFER_PART_BYTES}
            else:
                raw = cls.blob(catalog, row, read=contents is not None)
                if contents is not None:
                    contents[row["path"]] = raw
            result.append(file)
        return {**package, "files": result}

    def part(self, catalog, row, index):
        if catalog["schema"] != FULL_SCHEMA:
            raise HTTPException(404, "此目录未发布分段模型文件")
        geometry = catalog["geometry"]
        member = geometry.member(row["sha256"], row["size_bytes"])
        start = index * TRANSFER_PART_BYTES
        if index < 0 or start >= max(1, member.size_bytes):
            raise HTTPException(416, "模型文件分段超出范围")
        if member.size_bytes <= TRANSFER_PART_BYTES:
            raw = geometry.read(member)
        else:
            # The client verifies the complete encoded member and its decoded file.
            row = geometry.row
            raw = geometry.objects.read_range(row["object_key"], row["version_id"], row["size_bytes"],
                                              member.offset + start, min(TRANSFER_PART_BYTES, member.size_bytes - start))
        return raw, f"{member.sha256}-part{index}"
