"""Inventory and read back the immutable provider versions in a frozen recovery point."""

from contextlib import closing
import os

from local_platform.cluster_execution.artifacts import digest
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.storage import S3Versions


def frozen_revisions(db):
    if db.execute("SELECT 1 FROM artifact_uploads WHERE state='OPEN' LIMIT 1").fetchone():
        raise RuntimeError("Drain open artifact uploads before a joint recovery point")
    query = """
        SELECT u.project_id,u.artifact_id::text,u.artifact_revision,u.id::text,u.actor_id,
               u.provenance_kind,u.provenance,u.file_count,u.declared_bytes,r.manifest,r.manifest_sha256,
               COALESCE((SELECT jsonb_agg(jsonb_build_object('path',f.path,'object_key',f.object_key,
                   'version_id',f.version_id,'size_bytes',f.size_bytes,'sha256',f.sha256) ORDER BY f.path COLLATE "C")
                   FROM artifact_upload_files f WHERE f.upload_id=u.id),'[]'::jsonb)
          FROM artifact_uploads u LEFT JOIN artifact_revisions r ON r.upload_id=u.id
            AND (u.project_id,u.artifact_id,u.artifact_revision)=(r.project_id,r.artifact_id,r.revision)
         WHERE u.state IN ('COMMITTED','SEALED')
         ORDER BY u.project_id COLLATE "C",u.artifact_id,u.artifact_revision"""
    revisions = []
    with db.cursor(name="frozen_object_revisions") as rows:
        rows.execute(query)
        for project, artifact, revision, upload, actor, kind, provenance, count, size, manifest, checksum, files in rows:
            expected = {
                "schema_version": 1, "artifact_id": artifact, "revision": revision, "project_id": project,
                "provenance_kind": kind, "provenance": {**provenance, "actor_id": actor, "upload_session": upload},
                "files": files,
            }
            if (expected != manifest or digest(expected) != checksum or len(files) != count
                    or sum(f["size_bytes"] for f in files) != size or any(not f["version_id"] for f in files)):
                raise ValueError("Frozen artifact manifest differs from its upload identity or version inventory")
            revisions.append({"ref": artifact_ref(project, artifact, revision), "manifest_sha256": checksum, "files": files})
    return revisions


def verify_versions(revisions, credential):
    if not revisions:
        return
    path = credential or os.environ.get("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE")
    if not path:
        raise RuntimeError("An object-storage credential is required to verify the exact recovery versions")
    with closing(S3Versions(path, allow_http=os.environ.get("SIM_PLATFORM_ARTIFACT_ALLOW_HTTP") == "1")) as storage:
        for revision in revisions:
            for item in revision["files"]:
                storage.exact(item["object_key"], item["version_id"], item["size_bytes"], item["sha256"])
