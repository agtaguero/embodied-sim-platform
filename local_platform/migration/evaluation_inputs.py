"""Materialize and seal published native evaluation inputs on an administrator's PVC."""
import json
from pathlib import Path

from local_platform.cluster_execution.artifacts import digest, ordinary
from local_platform.native.input_stamp import replica_seal


def publish_replica(store, config, profile_id, area, claim_root):
    """Build or verify a read replica from the sealed object revision before issuing its stamp."""
    from tempfile import TemporaryDirectory
    from local_platform.cluster_execution.artifact_store.materialize import materialize
    from local_platform.cluster_execution.artifact_store.native_package import unpack
    from local_platform.cluster_execution.artifact_store.sealed_files import SealedFiles
    from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE, registration

    binding = getattr(config.profiles[profile_id], area + "_artifact")
    if not binding:
        raise ValueError("The selected profile has no fixed input in this area")
    revision = store.resolve("default", binding["ref"])
    if revision["sha256"] != binding["sha256"] or not revision["files"]:
        raise ValueError("Fixed replica input differs from its registered revision")
    sealed = SealedFiles(store.objects, revision["files"])
    rows = [{k: row[k] for k in ("path", "size_bytes", "sha256")} for row in sorted(revision["files"], key=lambda file: file["path"])]
    target = ordinary(claim_root, binding["sha256"], exists=False)
    with TemporaryDirectory(dir=claim_root) as staging:
        scratch = Path(staging)
        if area == "model":
            materialize(store, "default", binding["ref"], target)
        else:
            if [row["path"] for row in rows] != [ARCHIVE]:
                raise ValueError("Expected the registered source archive")
            root = target
            target = root / "source"
            root.mkdir(exist_ok=True)
            archive = scratch / ARCHIVE
            with archive.open("xb") as stream:
                sealed.read_into(ARCHIVE, stream)
            unpack(archive, target, binding, lambda: None, registration(binding["layout"]), runtime_root=config.runtime_root)
    fixed = {**binding, "content_sha256": digest(rows), "size_bytes": sum(row["size_bytes"] for row in rows)}
    return {"profile": profile_id, "ref": binding["ref"], "area": area, "directory": str(target),
            "seal": replica_seal(target, area, fixed, config.runtime_root)}


def main():
    import argparse
    from contextlib import closing
    from tempfile import TemporaryDirectory
    from local_platform.cluster_execution.artifact_store.api import configured_artifacts
    from local_platform.cluster_execution.configuration import ClusterConfiguration
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

    parser = argparse.ArgumentParser(description="Install or verify a versioned evaluation input on its mounted PVC")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--area", choices=("source", "model"), required=True)
    parser.add_argument("--claim-root", type=Path, required=True)
    args = parser.parse_args()
    config = ClusterConfiguration.load(args.config)
    with TemporaryDirectory() as work, closing(PostgresAttemptStore(work, database=PostgresAttemptDatabase(
            args.credential_file, None))) as ledger:
        store = configured_artifacts(ledger)
        if store is None:
            parser.error("The configured project requires object storage credentials")
        with closing(store.objects):
            print(json.dumps(publish_replica(store, config, args.profile, args.area, args.claim_root)))


if __name__ == "__main__":
    main()
