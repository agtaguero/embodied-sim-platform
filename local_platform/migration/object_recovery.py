"""Inventory and read back the immutable provider versions in a frozen recovery point."""

from contextlib import ExitStack, closing
from ipaddress import ip_address
import os
from urllib.parse import urlsplit

from local_platform.cluster_execution.artifacts import digest
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.storage import S3Versions, version_identity
from .artifacts import verify_frozen_imports


def frozen_revisions(db):
    return list(_validated_revisions(db))


def require_recoverable_inventory(db):
    """Exhaust the metadata check under the authority lock without retaining the backup list."""
    for _ in _validated_revisions(db):
        pass


def _validated_revisions(db):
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
    imports = {}
    with db.cursor(name="frozen_object_revisions") as rows:
        rows.execute(query)
        for project, artifact, revision, upload, actor, kind, provenance, count, size, manifest, checksum, files in rows:
            expected = {
                "schema_version": 1, "artifact_id": artifact, "revision": revision, "project_id": project,
                "provenance_kind": kind, "provenance": {**provenance, "actor_id": actor, "upload_session": upload},
                "files": files,
            }
            if (expected != manifest or digest(expected) != checksum or len(files) != count
                    or sum(f["size_bytes"] for f in files) != size):
                raise ValueError("Frozen artifact manifest differs from its upload identity or version inventory")
            for item in files:
                version_identity(item["version_id"])
            if (actor, kind) == ("domain-import", "IMPORT"):
                imports.setdefault(project, set()).add(checksum)
            yield {"ref": artifact_ref(project, artifact, revision), "manifest_sha256": checksum, "files": files}
    verify_frozen_imports(db, imports)


def _read_location(storage):
    # Compare actual read targets. Signing/worker aliases do not identify a copy.
    url = urlsplit(storage.client.meta.endpoint_url)
    host = url.hostname.rstrip(".").lower()
    try:
        host = str(ip_address(host))
    except ValueError:
        host = host.encode("idna").decode("ascii")
    return host, url.port or {"https": 443, "http": 80}[url.scheme], storage.bucket


def verify_versions(revisions, credential, *, replica=None):
    """Return true only for a nonempty exact read from two distinct logical locations."""
    if not any(revision["files"] for revision in revisions):
        return False
    if not credential:
        raise RuntimeError("An object-storage credential is required to verify the exact recovery versions")
    allow_http = os.environ.get("SIM_PLATFORM_ARTIFACT_ALLOW_HTTP") == "1"
    with ExitStack() as stack:
        stores = [stack.enter_context(closing(S3Versions(credential, allow_http=allow_http)))]
        if replica is not None:
            stores.append(stack.enter_context(closing(S3Versions(replica, allow_http=allow_http))))
            if _read_location(stores[0]) == _read_location(stores[1]):
                raise ValueError("A recovery copy cannot use the same object read endpoint and bucket")
        for storage in stores:
            for revision in revisions:
                for item in revision["files"]:
                    storage.exact(item["object_key"], item["version_id"], item["size_bytes"], item["sha256"])
        return len(stores) == 2
