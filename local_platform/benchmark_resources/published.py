"""Project-local, immutable benchmark catalogues and their exact object versions."""
import json
from pathlib import Path
import re
from urllib.parse import urlencode

from fastapi import HTTPException

from ..cluster_execution.artifact_store.sealed_files import SealedFiles
from .catalog import BENCHMARKS
from .files import MAX_BUNDLE, MAX_FILE, MAX_FILES, checked_path
from .geometry_pack import GeometryPack

SCHEMA = "benchmark-asset-catalog.v1"
FULL_SCHEMA = "benchmark-asset-catalog.v2"
INDEX_BYTES = 32 * 1024**2
PREPARED_INDEX_BYTES = 160 * 1024**2


class PublishedCatalogs:
    def __init__(self, store, settings):
        from ..cluster_execution.artifact_store.repository import parse_ref

        self.store = store
        self.refs = json.loads(Path(settings).read_bytes())
        if not isinstance(self.refs, dict) or not self.refs or not self.refs.keys() <= BENCHMARKS.keys():
            raise ValueError("Expected benchmark names and fixed project-local catalogue references")
        for ref in self.refs.values():
            parse_ref(ref, "default")

    def load(self, benchmark):
        ref = self.refs.get(benchmark)
        if ref is None:
            raise HTTPException(404, "此项目尚未发布该基准的资产目录")
        manifest = self.store.resolve("default", ref)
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
            raw = cls.blob(catalog, row, read=contents is not None)
            if contents is not None:
                contents[row["path"]] = raw
            result.append({**row, "url": url + "?" + urlencode({"path": row["path"], "sha256": row["sha256"]})})
        return {**package, "files": result}
