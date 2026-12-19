"""Seal a prepared benchmark catalogue in a project's versioned object store."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ..cluster_execution.artifact_store.materialize import ImportSource, import_files
from ..cluster_execution.artifact_store.sealed_files import SealedFiles
from ..cluster_execution.artifacts import ordinary
from .catalog import BENCHMARKS, KITCHEN_SCENE, SCENE_YAML_BYTES
from .files import MAX_FILE
from .geometry_pack import PACK, PACKAGE_METADATA_BYTES, GeometryPack, write_pack
from .published import FULL_SCHEMA, INDEX_BYTES, PREPARED_INDEX_BYTES, SCHEMA


class _LocalPack:
    def __init__(self, path):
        self.path = path
        self.size = path.stat().st_size
        self.objects = self

    def row(self, name):
        return {"object_key": name, "version_id": "local", "size_bytes": self.size}

    def read_member(self, key, version, capacity, offset, size, checksum):
        if not 0 <= offset <= offset + size <= self.size or size > max(MAX_FILE, PACKAGE_METADATA_BYTES):
            raise ValueError("Invalid prepared pack member bounds")
        with self.path.open("rb") as stream:
            stream.seek(offset)
            raw = stream.read(size)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
            raise ValueError("Invalid prepared pack member digest")
        return raw


def publish_catalog(store, directory, *, previous_ref=None):
    index_path = ordinary(directory, "catalog.json")
    if index_path.stat().st_size > PREPARED_INDEX_BYTES:
        raise ValueError("Catalogue index exceeds the read budget")
    raw = index_path.read_bytes()
    index = json.loads(raw)
    benchmark = index["benchmark"]
    schema = index.get("schema")
    if schema not in {SCHEMA, FULL_SCHEMA} or benchmark not in BENCHMARKS or (schema == SCHEMA and len(raw) > INDEX_BYTES):
        raise ValueError("Invalid benchmark catalogue")
    packed = schema == FULL_SCHEMA and "blob_offsets" in index
    if packed:
        if len(raw) > INDEX_BYTES:
            raise ValueError("Packed catalogue index exceeds the read budget")
        pack = ordinary(directory, PACK)
        geometry = GeometryPack(_LocalPack(pack), index["blob_offsets"], index.get("package_index", {}))
        packages = ({key: geometry.package(key) for key in index["package_index"]}
                    if "package_index" in index else index["packages"])
    else:
        packages = index["packages"]
    assets = {row["id"] for row in index["assets"]}
    unavailable = {row["id"] for row in index["assets"] if isinstance(row.get("preview_unavailable"), str)
                   and row["preview_unavailable"].strip()}
    definitions = set()
    for row in index["assets"]:
        if "scene_definition" in row:
            scene = row["scene_definition"]
            yaml = scene["yaml"].encode()
            if (benchmark != "robocasa" or row["root"] != "scenes" or not KITCHEN_SCENE.fullmatch(row["path"])
                    or len(yaml) > SCENE_YAML_BYTES or hashlib.sha256(yaml).hexdigest() != scene["sha256"]):
                raise ValueError("Invalid kitchen scene definition")
            definitions.add(row["id"])
    if (not assets or len(assets) != len(index["assets"]) or ((unavailable or definitions) and schema == SCHEMA)
            or unavailable & definitions or set(packages) != assets - unavailable - definitions):
        raise ValueError("Every asset needs a package or an explicit preview limitation")
    bundles = [package["bundle"] for package in packages.values()]
    bundles.extend(package["display_materials"]["bundle"] for package in packages.values()
                   if "display_materials" in package)
    if index["panda"] is not None:
        bundles.append(index["panda"])
    sizes = {}
    for bundle in bundles:
        for row in bundle["files"]:
            checksum, size = row["sha256"], row["size_bytes"]
            if (not re.fullmatch("[0-9a-f]{64}", checksum) or type(size) is not int
                    or not 0 <= size <= MAX_FILE or sizes.setdefault(checksum, size) != size):
                raise ValueError("Inconsistent catalogue blob declaration")
    with TemporaryDirectory(dir=Path(directory).parent) as scratch:
        inputs = {}
        if packed:
            for checksum, size in sizes.items():
                geometry.blob(checksum, size, read=True)
            inputs[PACK] = pack
            pack_size = pack.stat().st_size
        elif schema == FULL_SCHEMA:
            pack = Path(scratch) / PACK
            offsets, packages, pack_size = write_pack(pack, directory, sizes, index.pop("packages"))
            index.update(blob_offsets=offsets, package_index=packages)
            raw = json.dumps(index, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
            if len(raw) > INDEX_BYTES:
                raise ValueError("Packed catalogue index exceeds the read budget")
            inputs[PACK] = pack
        else:
            for sha, size in sizes.items():
                name = "blobs/" + sha
                blob = ImportSource(ordinary(directory, name))
                if blob.identity != {"sha256": sha, "size_bytes": size}:
                    raise ValueError("Catalogue blob differs from its declaration")
                inputs[name] = blob
        inputs["catalog.json"] = raw
        checksum = hashlib.sha256(raw).hexdigest()
        receipt = import_files(store, "default", "catalog-maintainer", "catalog:" + checksum, inputs,
                               previous_ref=previous_ref,
                               metadata={"type": schema, "benchmark": benchmark, "index_sha256": checksum})
    manifest = store.resolve("default", receipt["ref"])
    sealed = SealedFiles(store.objects, manifest["files"])
    if sealed.read("catalog.json", INDEX_BYTES) != raw:
        raise ValueError("Sealed catalogue differs from the prepared batch")
    if schema == FULL_SCHEMA:
        if sealed.row(PACK)["size_bytes"] != pack_size:
            raise ValueError("Sealed geometry size differs from the prepared batch")
    elif any(sealed.row("blobs/" + sha)["sha256"] != sha or sealed.row("blobs/" + sha)["size_bytes"] != size
             for sha, size in sizes.items()):
        raise ValueError("Sealed catalogue differs from the prepared batch")
    return {"ref": receipt["ref"], "manifest_sha256": manifest["sha256"], "index_sha256": checksum,
            "files": len(manifest["files"]), "bytes": sum(file["size_bytes"] for file in manifest["files"])}


def main():
    from ..cluster_execution.artifact_store.api import configured_artifacts
    from ..cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from ..cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--credential-file", type=Path, required=True, help="project database connection file")
    parser.add_argument("--previous-ref", help="publish a complete replacement of this exact revision; include every asset to retain")
    args = parser.parse_args()
    with TemporaryDirectory() as scratch, closing(PostgresAttemptStore(
        scratch, database=PostgresAttemptDatabase(args.credential_file, None)
    )) as ledger:
        store = configured_artifacts(ledger)
        if store is None:
            parser.error("Set SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE for the target project")
        with closing(store.objects):
            print(json.dumps(publish_catalog(store, args.directory, previous_ref=args.previous_ref)))


if __name__ == "__main__":
    main()
