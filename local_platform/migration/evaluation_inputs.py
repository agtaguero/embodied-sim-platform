"""Materialize and seal published native evaluation inputs on an administrator's PVC."""
import json
import os
from pathlib import Path

from local_platform.cluster_execution.artifacts import digest, ordinary
from local_platform.native.input_stamp import replica_seal


def publish_replica(store, config, profile_id, area, claim_root, *, verify_only=False):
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
    if area == "source" and [row["path"] for row in rows] != [ARCHIVE]:
        raise ValueError("Expected the registered source archive")
    root = ordinary(claim_root, binding["sha256"], exists=False)
    target = ordinary(root, "source", exists=False) if area == "source" else root
    size = sum(row["size_bytes"] for row in rows)
    fixed = {**binding, "content_sha256": digest(rows), "size_bytes": size}
    result = {"profile": profile_id, "ref": binding["ref"], "area": area, "directory": str(target)}
    if verify_only:
        # The registered seal binds the revision, placement and actual bytes. Never issue a replacement here.
        pinned = config.evaluation_input_replicas.get(profile_id, {}).get(area)
        if not pinned or replica_seal(target, area, fixed, config.runtime_root) != pinned:
            raise ValueError("Existing input does not match a registered seal")
        return {**result, "seal": pinned, "verified_existing": True}

    # Check the known lower bound before the first object download. Source publication needs the
    # archive and the unpacked tree at once. Rechecking a tree already on disk needs only the ZIP.
    exists = target.exists()
    required = (size if area == "source" or not exists else 0)
    if area == "source" and not exists:
        required += binding["expanded_bytes"]
    space = os.statvfs(claim_root)
    if required > space.f_bavail * space.f_frsize:
        raise ValueError("Insufficient space on the evaluation input volume")
    if area == "model":
        materialize(store, "default", binding["ref"], target)
    else:
        with TemporaryDirectory(dir=claim_root) as staging:
            root.mkdir(exist_ok=True)
            archive = Path(staging) / ARCHIVE
            with archive.open("xb") as stream:
                sealed.read_into(ARCHIVE, stream)
            unpack(archive, target, binding, lambda: None, registration(binding["layout"]), runtime_root=config.runtime_root)
    return {**result, "seal": replica_seal(target, area, fixed, config.runtime_root)}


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
    parser.add_argument("--verify-only", action="store_true",
                        help="Read the registered seal and the existing replica without staging or downloading objects")
    args = parser.parse_args()
    config = ClusterConfiguration.load(args.config)
    with TemporaryDirectory() as work, closing(PostgresAttemptStore(work, database=PostgresAttemptDatabase(
            args.credential_file, None))) as ledger:
        store = configured_artifacts(ledger)
        if store is None:
            parser.error("The configured project requires object storage credentials")
        with closing(store.objects):
            print(json.dumps(publish_replica(store, config, args.profile, args.area, args.claim_root,
                                             verify_only=args.verify_only)))


if __name__ == "__main__":
    main()
