"""Reconcile transfer leftovers by exact version after all issued tickets expire."""

import logging

from local_platform.cluster_execution.models import AttemptConflict
from .repository import MAX_TICKET_SECONDS, artifact_ref


_VERIFIED_FAILURE = """FROM artifact_uploads u JOIN result_candidates c ON (c.artifact_upload_id,c.task_id,c.attempt_id)=
                    (u.id,u.task_id,u.attempt_id)
               JOIN artifact_manifests m ON m.digest=c.manifest_digest
               JOIN task_attempts a ON (a.task_id,a.attempt_id)=(c.task_id,c.attempt_id)
               JOIN remote_attempts r ON r.attempt_id=c.attempt_id
               WHERE u.provenance_kind='ATTEMPT' AND a.reclaimed
               AND r.state='failed' AND r.cleanup_complete=1 AND r.objects_cleaned=1 AND r.cancelled_at IS NULL
               AND u.state IN ('SEALED','DISCARDED') AND c.outcome='failed' AND m.manifest->>'attempt_id'=c.attempt_id
               AND m.manifest->>'pod_uid'=c.pod_uid AND NOT EXISTS(
                   SELECT 1 FROM publications p WHERE p.artifact_upload_id=u.id)"""


def discard_upload(store, upload, project, actor):
    with store._transaction():
        row = store._session(upload, project, actor, lock=True, writable=False)
        if row["state"] == "COMMITTED":
            raise AttemptConflict("ARTIFACT_ALREADY_COMMITTED")
        if row["attempt_id"]:
            raise AttemptConflict("Worker candidates require verified task reclamation")
        row = store.db.execute(
            "UPDATE artifact_uploads SET state='DISCARDED' WHERE id=%s RETURNING *", (upload,)
        ).fetchone()
        return store._receipt(row)


def retire_diagnostic(store, project, attempt_id, *, expected_manifest=None):
    """List one verified failure's bytes, or queue precisely that manifest for retirement."""
    with store._transaction(read=expected_manifest is None):
        row = store.db.execute(
            """SELECT u.id,u.artifact_id,u.artifact_revision,u.state,u.declared_bytes,c.manifest_digest
               """ + _VERIFIED_FAILURE + " AND u.project_id=%s AND u.attempt_id=%s" +
            (" FOR UPDATE OF u" if expected_manifest is not None else ""), (project, attempt_id)
        ).fetchone()
        if row is None:
            raise AttemptConflict("No verified, reclaimed failure diagnostic matches this project and attempt")
        ref = artifact_ref(project, row["artifact_id"], row["artifact_revision"])
        files = store.db.execute(
            "SELECT path,size_bytes,sha256,version_id FROM artifact_upload_files WHERE upload_id=%s ORDER BY path",
            (row["id"],)
        ).fetchall()
        if any(not f["version_id"] for f in files) or sum(f["size_bytes"] for f in files) != row["declared_bytes"]:
            raise AttemptConflict("Diagnostic file inventory differs from the sealed upload")
        state = row["state"]
        if expected_manifest is not None:
            if row["manifest_digest"] != expected_manifest:
                raise AttemptConflict("The diagnostic manifest does not match the reviewed checksum")
            if state == "SEALED":
                store.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,7319))", (ref,))
                store.db.execute("""UPDATE artifact_uploads SET state='DISCARDED',gc_checked_at=NULL,
                    expires_at=greatest(expires_at,clock_timestamp()+make_interval(secs=>%s)) WHERE id=%s""",
                    (MAX_TICKET_SECONDS,row["id"]))
                state = "DISCARDED"
        return {"project":project,"attempt_id":attempt_id,"upload_id":str(row["id"]),"ref":ref,"state":state,
                "manifest_sha256":row["manifest_digest"],"bytes":row["declared_bytes"],"files":files}


def expire_failure_diagnostics(store, *, limit=16, stopping=lambda: False):
    """Retire reclaimed failures seven days after completion and finish their exact-version GC."""
    with store._transaction(read=True):
        due = store.db.execute(
            "SELECT u.project_id,u.attempt_id,u.id,u.state,c.manifest_digest " + _VERIFIED_FAILURE + """
            AND ((u.state='SEALED' AND r.finished_at <= clock_timestamp() - interval '7 days')
              OR (u.state='DISCARDED' AND u.gc_checked_at IS NULL AND u.expires_at<=clock_timestamp()))
            ORDER BY u.diagnostic_scan_at NULLS FIRST,r.finished_at,u.id LIMIT %s""", (limit,)).fetchall()
    completed = 0
    for row in due:
        if stopping():
            break
        with store._transaction():
            store.db.execute("UPDATE artifact_uploads SET diagnostic_scan_at=clock_timestamp() WHERE id=%s", (row["id"],))
        try:
            if row["state"] == "SEALED":
                retire_diagnostic(store, row["project_id"], row["attempt_id"], expected_manifest=row["manifest_digest"])
            else:
                collect_garbage(store, upload_id=row["id"], stopping=stopping)
            completed += 1
        except Exception:
            logging.getLogger(__name__).exception("Could not retire failed diagnostic %s", row["id"])
    return completed


def collect_garbage(store, *, limit=16, upload_id=None, stopping=lambda: False):
    if type(limit) is not int or not 1 <= limit <= 256:
        raise ValueError("Invalid artifact collection limit")
    with store._transaction(read=True):
        due = store.db.execute(
            """SELECT u.id FROM artifact_uploads u WHERE expires_at<=clock_timestamp()
            AND (%s::uuid IS NULL OR u.id=%s::uuid)
            AND (u.gc_checked_at IS NULL OR u.gc_checked_at<clock_timestamp()-interval '1 hour')
            AND (u.attempt_id IS NULL OR u.state='COMMITTED' OR EXISTS (
                SELECT 1 FROM task_attempts a JOIN tasks t ON a.task_id=t.id WHERE a.attempt_id=u.attempt_id
                AND a.reclaimed AND (t.current_attempt_id IS DISTINCT FROM a.attempt_id OR t.status IN ('FAILED','CANCELLED','EXPIRED'))))
            ORDER BY u.gc_checked_at NULLS FIRST,u.expires_at,u.id LIMIT %s""",
            (upload_id, upload_id, limit),
        ).fetchall()
    removed = 0
    for item in due:
        upload = item["id"]
        with store._transaction():
            row = store.db.execute(
                """SELECT * FROM artifact_uploads WHERE id=%s AND expires_at<=clock_timestamp()
                FOR UPDATE""",
                (upload,),
            ).fetchone()
            if not row:
                continue
            retained = row["state"] == "COMMITTED"
            if row["state"] == "SEALED" and row["attempt_id"]:
                # A valid, current failure candidate can still be undergoing byte verification.
                # A verified diagnostic stays readable across retries without becoming an input.
                retained = store.db.execute(
                    """SELECT 1 FROM result_candidates c JOIN tasks t ON t.id=c.task_id
                       WHERE c.artifact_upload_id=%s AND c.outcome='failed' AND (
                         t.current_attempt_id=c.attempt_id AND t.status='FAILED' AND t.desired_state='RUN'
                         OR EXISTS (SELECT 1 FROM artifact_manifests m WHERE m.digest=c.manifest_digest
                                    AND m.manifest->>'attempt_id'=c.attempt_id))""", (upload,)
                ).fetchone() is not None
            if not retained:
                store.db.execute("UPDATE artifact_uploads SET state='DISCARDED' WHERE id=%s", (upload,))
            files = store.db.execute("SELECT * FROM artifact_upload_files WHERE upload_id=%s", (upload,)).fetchall()
        for f in files:
            if stopping():
                return {"uploads_checked": 0, "versions_removed": removed}
            key = f["object_key"]
            keep = f["version_id"] if retained else None
            for multipart in store.objects.multipart(key):
                if stopping():
                    return {"uploads_checked": 0, "versions_removed": removed}
                try:
                    store.objects.client.abort_multipart_upload(
                        Bucket=store.objects.bucket, Key=key, UploadId=multipart
                    )
                except store.objects.client.exceptions.NoSuchUpload:
                    pass
            for version in store.objects.versions(key):
                if stopping():
                    return {"uploads_checked": 0, "versions_removed": removed}
                if version == keep:
                    continue
                with store._transaction():
                    store.db.execute(
                        """INSERT INTO artifact_gc(object_key,version_id,upload_id) VALUES(%s,%s,%s)
                        ON CONFLICT DO NOTHING""",
                        (key, version, upload),
                    )
                store.objects.client.delete_object(Bucket=store.objects.bucket, Key=key, VersionId=version)
                if version in store.objects.versions(key):
                    raise RuntimeError("Deletion of an exact orphan version could not be confirmed")
                with store._transaction():
                    store.db.execute(
                        """UPDATE artifact_gc SET removed_at=clock_timestamp() WHERE object_key=%s
                        AND version_id=%s AND removed_at IS NULL""",
                        (key, version),
                    )
                removed += 1
            # A response can be lost after deletion but before its SQL acknowledgement.
            remaining = store.objects.versions(key)
            with store._transaction():
                store.db.execute(
                    """UPDATE artifact_gc SET removed_at=clock_timestamp() WHERE object_key=%s
                    AND removed_at IS NULL AND NOT(version_id=ANY(%s::text[]))""",
                    (key, remaining),
                )
        with store._transaction():
            # A retention scan that started before an explicit retirement cannot
            # refund the charge while that scan still retains the named version.
            store.db.execute("""UPDATE artifact_uploads SET gc_checked_at=clock_timestamp()
                              WHERE id=%s AND state=%s AND expires_at<=clock_timestamp()""",
                             (upload, row["state"] if retained else "DISCARDED"))
    return {"uploads_checked": len(due), "versions_removed": removed}
