"""Reconcile transfer leftovers by exact version after all issued tickets expire."""

from local_platform.cluster_execution.models import AttemptConflict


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


def collect_garbage(store, *, limit=16):
    if type(limit) is not int or not 1 <= limit <= 256:
        raise ValueError("Invalid artifact collection limit")
    with store._transaction(read=True):
        due = store.db.execute(
            """SELECT u.id FROM artifact_uploads u WHERE expires_at<=clock_timestamp()
            AND (u.gc_checked_at IS NULL OR u.gc_checked_at<clock_timestamp()-interval '1 hour')
            AND (u.attempt_id IS NULL OR u.state='COMMITTED' OR EXISTS (
                SELECT 1 FROM task_attempts a JOIN tasks t ON a.task_id=t.id WHERE a.attempt_id=u.attempt_id
                AND a.reclaimed AND (t.current_attempt_id IS DISTINCT FROM a.attempt_id OR t.status IN ('FAILED','CANCELLED','EXPIRED'))))
            ORDER BY u.gc_checked_at NULLS FIRST,u.expires_at,u.id LIMIT %s""",
            (limit,),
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
            key = f["object_key"]
            keep = f["version_id"] if retained else None
            for multipart in store.objects.multipart(key):
                try:
                    store.objects.client.abort_multipart_upload(
                        Bucket=store.objects.bucket, Key=key, UploadId=multipart
                    )
                except store.objects.client.exceptions.NoSuchUpload:
                    pass
            for version in store.objects.versions(key):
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
            store.db.execute("UPDATE artifact_uploads SET gc_checked_at=clock_timestamp() WHERE id=%s", (upload,))
    return {"uploads_checked": len(due), "versions_removed": removed}
