"""Project-local, immutable benchmark catalogues and their exact object versions."""
import json
from pathlib import Path
import re
from urllib.parse import urlencode

from fastapi import HTTPException

from ..cluster_execution.artifact_store.sealed_files import SealedFiles
from .catalog import BENCHMARKS
from .files import MAX_BUNDLE, MAX_FILE, MAX_FILES, checked_path

SCHEMA = "benchmark-asset-catalog.v1"
INDEX_BYTES = 32 * 1024**2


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
        if index.get("schema") != SCHEMA or index.get("benchmark") != benchmark:
            raise ValueError("Published catalogue does not match the requested benchmark")
        return {**index, "sealed": sealed, "catalog_ref": ref}

    @staticmethod
    def bundle(catalog, package, url, contents=None):
        rows = package["files"]
        if len(rows) > MAX_FILES or sum(row["size_bytes"] for row in rows) > MAX_BUNDLE:
            raise ValueError("Published visual dependencies exceed the bundle budget")
        result = []
        for row in rows:
            checked_path(row["path"])
            member = "blobs/" + row["sha256"]
            sealed = catalog["sealed"].row(member)
            if (not re.fullmatch("[0-9a-f]{64}", row["sha256"]) or sealed["size_bytes"] != row["size_bytes"]
                    or sealed["sha256"] != row["sha256"] or row["size_bytes"] > MAX_FILE):
                raise ValueError("Published asset differs from its sealed file manifest")
            if contents is not None:
                contents[row["path"]] = catalog["sealed"].read(member, MAX_FILE)
            result.append({**row, "url": url + "?" + urlencode({"path": row["path"], "sha256": row["sha256"]})})
        return {**package, "files": result}
