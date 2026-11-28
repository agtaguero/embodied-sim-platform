"""Seal a prepared benchmark catalogue in a project's versioned object store."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ..cluster_execution.artifact_store.materialize import import_files
from ..cluster_execution.artifact_store.sealed_files import SealedFiles
from ..cluster_execution.artifacts import file_identity, ordinary
from .catalog import BENCHMARKS
from .published import INDEX_BYTES, SCHEMA


def publish_catalog(store, directory, *, previous_ref=None):
    index_path = ordinary(directory, "catalog.json")
    if index_path.stat().st_size > INDEX_BYTES:
        raise ValueError("Catalogue index exceeds the read budget")
    raw = index_path.read_bytes()
    index = json.loads(raw)
    benchmark = index["benchmark"]
    if index.get("schema") != SCHEMA or benchmark not in BENCHMARKS:
        raise ValueError("Invalid benchmark catalogue")
    assets = {row["id"] for row in index["assets"]}
    if not assets or set(index["packages"]) != assets:
        raise ValueError("Catalogue packages must cover the selected assets")
    inputs = {"catalog.json": raw}
    bundles = [package["bundle"] for package in index["packages"].values()]
    bundles.extend(package["display_materials"]["bundle"] for package in index["packages"].values()
                   if "display_materials" in package)
    if index["panda"] is not None:
        bundles.append(index["panda"])
    sizes = {}
    for bundle in bundles:
        for row in bundle["files"]:
            checksum, size = row["sha256"], row["size_bytes"]
            if not re.fullmatch("[0-9a-f]{64}", checksum) or sizes.setdefault(checksum, size) != size:
                raise ValueError("Inconsistent catalogue blob declaration")
    for checksum, size in sizes.items():
        name = "blobs/" + checksum
        path = ordinary(directory, name)
        if file_identity(path) != {"sha256": checksum, "size_bytes": size}:
            raise ValueError("Catalogue blob differs from its declaration")
        inputs[name] = path
    checksum = hashlib.sha256(raw).hexdigest()
    receipt = import_files(store, "default", "catalog-maintainer", "catalog:" + checksum, inputs,
                           previous_ref=previous_ref,
                           metadata={"type": SCHEMA, "benchmark": benchmark, "index_sha256": checksum})
    manifest = store.resolve("default", receipt["ref"])
    sealed = SealedFiles(store.objects, manifest["files"])
    if sealed.read("catalog.json", INDEX_BYTES) != raw or any(
        sealed.row("blobs/" + sha)["sha256"] != sha or sealed.row("blobs/" + sha)["size_bytes"] != size
        for sha, size in sizes.items()
    ):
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
    parser.add_argument("--previous-ref", help="append to this exact previous catalogue revision")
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
