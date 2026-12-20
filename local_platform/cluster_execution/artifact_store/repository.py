"""Upload receipts, immutable revisions and fenced publication in the platform database."""

from __future__ import annotations

from contextlib import contextmanager
from math import ceil
import re
from uuid import UUID, uuid4

from local_platform.cluster_execution.artifacts import digest, identifier, relative
from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced
from .storage import MAX_PARTS, MIB, file_plan, version_identity


def artifact_ref(project, artifact, revision):
    return f"artifact://{identifier(project)}/{UUID(str(artifact))}@{revision}"


def parse_ref(value, project):
    if not isinstance(value, str):
        raise ValueError("Invalid artifact reference")
    match = re.fullmatch(r"artifact://([^/]+)/([0-9a-f-]{36})@([1-9][0-9]{0,17})", value)
    if not match or match[1] != project or artifact_ref(project, match[2], int(match[3])) != value:
        raise ValueError("Invalid project or immutable artifact revision")
    return match[2], int(match[3])


MAX_TICKET_SECONDS = 900


class ArtifactStore:
    def __init__(self, ledger, objects, *, max_bytes=16 * 1024**3, ticket_seconds=120, upload_seconds=3600):
        if max_bytes <= 0 or not 1 <= ticket_seconds <= MAX_TICKET_SECONDS or not 1 <= upload_seconds <= 86400:
            raise ValueError("Invalid object-storage transfer budgets")
        self.ledger, self.db, self.objects = ledger, ledger.db, objects
        self.max_bytes, self.ticket_seconds, self.upload_seconds = max_bytes, ticket_seconds, upload_seconds
        from .domain_files import DomainFiles
        self.domain_files = DomainFiles(self, ledger.directory)

    @contextmanager
    def _transaction(self, *, read=False, worker=None, stage=False):
        identity = {"attempt_id": worker["attempt_id"]} if worker else {}
        with self.ledger.unit_of_work(read_only=read and not worker, **identity) as work:
            if worker:
                self._authorize(work, worker, stage=stage)
            yield

    def _authorize(self, work, worker, *, stage):
        import hashlib
        from local_platform.cluster_execution.models import ObservationPending

        attempt_id = worker["attempt_id"]
        task = work.tasks.for_attempt(attempt_id)
        attempt = self.ledger.authenticate(attempt_id, fencing_token=worker["fencing_token"], token=worker["token"])
        if task["desired_state"] != "RUN" or task["current_attempt_id"] != attempt_id or attempt["cancelled_at"]:
            raise AttemptFenced("Artifact access belongs to a cancelled or superseded attempt")
        if stage:
            if (
                task["status"] != "STARTING"
                or self.db.execute(
                    "SELECT clock_timestamp()>=%s::timestamptz", (task["startup_deadline_at"],)
                ).fetchone()[0]
            ):
                raise AttemptFenced("Input staging is no longer authorized")
            if attempt["pod_uid"] not in {None, worker["pod_uid"]}:
                raise AttemptFenced("Input staging belongs to another Pod")
            observed = self.db.execute(
                """SELECT 1 FROM observed_pods WHERE attempt_id=%s AND pod_uid=%s AND job_uid=%s
                AND currently_eligible AND eligible_until>clock_timestamp()""",
                (attempt_id, worker["pod_uid"], attempt["job_uid"]),
            ).fetchone()
            if not observed:
                raise ObservationPending("POD_NOT_VERIFIED")
        else:
            if (
                task["status"] != "RUNNING"
                or attempt["pod_uid"] != worker["pod_uid"]
                or work.scheduler.deadline(task["id"])[0] == "RUN_DEADLINE"
            ):
                raise AttemptFenced("Artifact upload is outside the current worker grant")
            work.leases.check(attempt, hashlib.sha256(worker["token"].encode()).hexdigest())
        return task, attempt

    @staticmethod
    def _receipt(row):
        return {
            "schema_version": 1,
            "upload_id": row["id"],
            "ref": artifact_ref(row["project_id"], row["artifact_id"], row["artifact_revision"]),
            "state": row["state"],
            "size_bytes": row["declared_bytes"],
            "file_count": row["file_count"],
            "expires_at": row["expires_at"],
        }

    def _volume_inputs(self, attempt):
        # Read only on a would-be overrun. The ledger verifies the frozen manifest digest.
        if not attempt.get("job_manifest_sha256"):
            return False
        job = self.ledger.manifest(attempt["attempt_id"])
        if not job:
            return False
        metadata = job.get("metadata", {})
        annotations = metadata.get("annotations", {})
        if (metadata.get("labels", {}).get("execution.sim-platform.io/attempt") != attempt["attempt_id"]
                or annotations.get("execution.sim-platform.io/request-sha256") != attempt["request_sha256"]
                or annotations.get("execution.sim-platform.io/volume-inputs") != attempt["request_sha256"]):
            return False
        payload = attempt["envelope"]["payload"]
        prepared = payload.get("prepared_generation")
        volumes = job["spec"]["template"]["spec"]["volumes"]
        claims = {v["name"]: v["persistentVolumeClaim"] for v in volumes if "persistentVolumeClaim" in v}
        if prepared:
            cache = claims.get("generation-cache", {})
            publishing = attempt["envelope"]["handler"] == "generation.freeze"
            return cache.get("claimName") == prepared["claim"] and cache.get("readOnly") is (not publishing)
        return all(claims.get("published-" + area, {}).get("readOnly") is True
                   for area in ("source", "model") if payload.get(area + "_inputs"))

    def open_upload(
        self,
        project,
        actor,
        key,
        files,
        *,
        provenance_kind="USER_UPLOAD",
        metadata=None,
        previous_ref=None,
        worker=None,
        maximum=None,
    ):
        from psycopg.types.json import Jsonb

        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 256
            or provenance_kind not in {"USER_UPLOAD", "IMPORT", "ATTEMPT"}
        ):
            raise ValueError("Invalid upload identity")
        if (worker is not None) != (provenance_kind == "ATTEMPT"):
            raise ValueError("Attempt uploads require the current worker credential")
        project = identifier(project)
        metadata = dict(metadata or {})
        plan = file_plan(files, min(self.max_bytes, maximum) if maximum is not None else self.max_bytes)
        signature = digest({"files": plan, "kind": provenance_kind, "metadata": metadata, "previous_ref": previous_ref})
        old = parse_ref(previous_ref, project) if previous_ref else None
        with self.ledger.unit_of_work(**({"attempt_id": worker["attempt_id"]} if worker else {})) as work:
            task = attempt = None
            if worker:
                task, attempt = self._authorize(work, worker, stage=False)
                if task["project_id"] != project:
                    raise AttemptFenced("Artifact project differs from task project")
                from ..artifacts import OBJECT_SCHEMA

                payload = attempt["envelope"]["payload"]
                if payload.get("schema") != OBJECT_SCHEMA:
                    raise AttemptFenced("Worker has no object-backed input and output grant")
                frozen = self.resolve(project, payload["artifact_ref"])
                if frozen["sha256"] != payload["artifact_manifest_sha256"]:
                    raise AttemptFenced("Worker frozen input revision differs")
                resource_bytes = attempt["envelope"]["requirements"]["ephemeral_storage_mib"] * MIB - sum(
                    f["size_bytes"] for f in frozen["files"]
                )
                fixed_bytes = 0
                if payload.get("model_inputs"):
                    fixed_bytes += payload["model_inputs"]["size_bytes"]
                    metadata["model_inputs"] = payload["model_inputs"]
                if payload.get("source_inputs"):
                    source = payload["source_inputs"]
                    fixed_bytes += source["size_bytes"] + source["expanded_bytes"]
                    metadata["source_inputs"] = source
                output_bytes = sum(row["size_bytes"] for row in plan)
                if (output_bytes > resource_bytes
                        or output_bytes + fixed_bytes > resource_bytes and not self._volume_inputs(attempt)):
                    raise ValueError("Worker output exceeds its frozen byte budget")
                metadata.update(
                    task_id=task["id"],
                    attempt_id=attempt["attempt_id"],
                    pod_uid=worker["pod_uid"],
                    attempt_fence=attempt["fencing_token"],
                    profile_digest=attempt["envelope"]["profile_sha256"],
                    image_digest=attempt["envelope"]["image_digest"],
                    input_manifest_sha256=attempt["envelope"]["payload"].get("input_manifest_sha256"),
                )
            self.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,9201))", (digest([project, actor, key]),))
            prior = self.db.execute(
                """SELECT *,expires_at < clock_timestamp() + interval '1 second' AS transfer_expired
                FROM artifact_uploads WHERE project_id=%s AND actor_id=%s AND request_key=%s
                ORDER BY artifact_revision DESC LIMIT 1 FOR UPDATE""",
                (project, actor, key),
            ).fetchone()
            if prior:
                if prior["request_sha256"] != signature:
                    raise AttemptConflict("IDEMPOTENCY_CONFLICT")
                if (worker is not None or prior["state"] in {"SEALED", "COMMITTED"}
                        or (prior["state"] == "OPEN" and not prior["transfer_expired"])):
                    return self._receipt(prior)
                if prior["state"] == "OPEN":
                    self.db.execute("UPDATE artifact_uploads SET state='DISCARDED' WHERE id=%s", (prior["id"],))
                # Renew this series only while the aborted revision is still its
                # tip. Old tickets, multipart sessions and GC keep their own keys.
                old = (prior["artifact_id"], prior["artifact_revision"])
            artifact = old[0] if old else str(uuid4())
            if not old:
                self.db.execute(
                    "INSERT INTO artifact_series(project_id,artifact_id,owner_id) VALUES(%s,%s,%s)",
                    (project, artifact, actor),
                )
            series = self.db.execute(
                """SELECT * FROM artifact_series WHERE project_id=%s AND artifact_id=%s FOR UPDATE""",
                (project, artifact),
            ).fetchone()
            if not series or series["owner_id"] != actor:
                raise KeyError("Artifact does not exist")
            if old and series["last_revision"] != old[1]:
                raise AttemptConflict("ARTIFACT_REVISION_CONFLICT")
            revision = series["last_revision"] + 1
            self.db.execute(
                "UPDATE artifact_series SET last_revision=%s WHERE project_id=%s AND artifact_id=%s",
                (revision, project, artifact),
            )
            row = self.db.execute(
                """INSERT INTO artifact_uploads(project_id,actor_id,request_key,request_sha256,
                artifact_id,artifact_revision,provenance_kind,provenance,declared_bytes,file_count,expires_at,
                task_id,attempt_id,attempt_fence,pod_uid)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s),%s,%s,%s,%s) RETURNING *""",
                (
                    project,
                    actor,
                    key,
                    signature,
                    artifact,
                    revision,
                    provenance_kind,
                    Jsonb(metadata),
                    sum(r["size_bytes"] for r in plan),
                    len(plan),
                    self.upload_seconds,
                    task["id"] if task else None,
                    attempt["attempt_id"] if attempt else None,
                    attempt["fencing_token"] if attempt else None,
                    worker["pod_uid"] if worker else None,
                ),
            ).fetchone()
            for item in plan:
                name = f"artifacts/{project}/{row['id']}/{uuid4().hex}"
                part_size = max(8 * MIB, ceil(item["size_bytes"] / (MAX_PARTS * MIB)) * MIB)
                self.db.execute(
                    """INSERT INTO artifact_upload_files(upload_id,path,object_key,size_bytes,sha256,part_size)
                    VALUES(%s,%s,%s,%s,%s,%s)""",
                    (row["id"], item["path"], name, item["size_bytes"], item["sha256"], part_size),
                )
            return self._receipt(row)

    def _session(self, upload, project, actor, *, worker=None, lock=False, writable=True):
        row = self.db.execute(
            """SELECT *,floor(extract(epoch FROM expires_at-clock_timestamp()))::bigint AS remaining
            FROM artifact_uploads WHERE id=%s AND project_id=%s AND actor_id=%s"""
            + (" FOR UPDATE" if lock else ""),
            (upload, project, actor),
        ).fetchone()
        if not row or (
            row["attempt_id"] is not None
            and (
                worker is None
                or (row["attempt_id"], row["attempt_fence"], row["pod_uid"])
                != (worker["attempt_id"], worker["fencing_token"], worker["pod_uid"])
            )
        ):
            raise KeyError("Upload session does not exist")
        if writable and (row["state"] != "OPEN" or row["remaining"] <= 0):
            raise AttemptConflict("UPLOAD_CLOSED_OR_EXPIRED")
        return row

    def _file(self, upload, path):
        row = self.db.execute(
            "SELECT * FROM artifact_upload_files WHERE upload_id=%s AND path=%s", (upload, relative(path))
        ).fetchone()
        if not row:
            raise KeyError("File was not declared in this upload")
        return row

    def file(self, upload, project, actor, path, *, worker=None):
        with self._transaction(read=True, worker=worker):
            session = self._session(upload, project, actor, worker=worker)
            ttl = min(self.ticket_seconds, session["remaining"])
            if worker:
                remaining = self.db.execute(
                    """SELECT floor(extract(epoch FROM
                    least(l.expires_at,t.run_deadline_at)-clock_timestamp()))::bigint
                    FROM worker_leases l JOIN task_attempts a USING(attempt_id)
                    JOIN tasks t ON t.id=a.task_id WHERE l.attempt_id=%s""",
                    (worker["attempt_id"],),
                ).fetchone()[0]
                ttl = min(ttl, remaining)
                if ttl < 1:
                    raise AttemptFenced("No transfer time remains in the current worker lease")
            return self._file(upload, path), ttl

    def confirm(self, upload, project, actor, path, version, *, worker=None):
        version = version_identity(version)
        with self._transaction(worker=worker):
            self._session(upload, project, actor, worker=worker, lock=True)
            row = self._file(upload, path)
            if row["size_bytes"] > row["part_size"] or row["multipart_state"] != "NONE":
                raise AttemptConflict("MULTIPART_COMPLETION_REQUIRED")
            if row["version_id"] and row["version_id"] != version:
                raise AttemptConflict("FILE_VERSION_ALREADY_BOUND")
            self.db.execute(
                "UPDATE artifact_upload_files SET version_id=%s WHERE upload_id=%s AND path=%s", (version, upload, path)
            )
        return {"path": path, "version_id": version}

    def seal(self, upload, project, actor, *, worker=None):
        from psycopg.types.json import Jsonb

        with self._transaction(read=True, worker=worker):
            row = self._session(upload, project, actor, worker=worker, writable=False)
            if row["state"] in {"SEALED", "COMMITTED"}:
                return self._receipt(row)
            self._session(upload, project, actor, worker=worker)
            files = self.db.execute(
                """SELECT path,object_key,version_id,size_bytes,sha256 FROM artifact_upload_files
                WHERE upload_id=%s ORDER BY path COLLATE "C" """,
                (upload,),
            ).fetchall()
        # Never hold a PostgreSQL transaction while verifying large object bytes.
        if len(files) != row["file_count"] or any(not f["version_id"] for f in files):
            raise AttemptConflict("UPLOAD_INCOMPLETE")
        for f in files:
            self.objects.exact(f["object_key"], f["version_id"], f["size_bytes"], f["sha256"])
        manifest = {
            "schema_version": 1,
            "artifact_id": row["artifact_id"],
            "revision": row["artifact_revision"],
            "project_id": project,
            "provenance_kind": row["provenance_kind"],
            "provenance": {**row["provenance"], "actor_id": actor, "upload_session": upload},
            "files": files,
        }
        with self._transaction(worker=worker):
            row = self._session(upload, project, actor, worker=worker, lock=True, writable=False)
            if row["state"] in {"SEALED", "COMMITTED"}:
                return self._receipt(row)
            self._session(upload, project, actor, worker=worker)
            self.db.execute(
                """INSERT INTO artifact_revisions(project_id,artifact_id,revision,upload_id,manifest,manifest_sha256)
                VALUES(%s,%s,%s,%s,%s,%s)""",
                (project, row["artifact_id"], row["artifact_revision"], upload, Jsonb(manifest), digest(manifest)),
            )
            return self._receipt(
                self.db.execute(
                    "UPDATE artifact_uploads SET state=%s WHERE id=%s RETURNING *",
                    ("SEALED" if worker else "COMMITTED", upload),
                ).fetchone()
            )

    def resolve(self, project, ref, *, candidate=None):
        artifact, revision = parse_ref(ref, project)
        with self._transaction(read=True):
            row = self.db.execute(
                """SELECT r.manifest,r.manifest_sha256 FROM artifact_revisions r
                JOIN artifact_uploads u ON r.upload_id=u.id WHERE (r.project_id,r.artifact_id,r.revision)=(%s,%s,%s)
                AND (u.state='COMMITTED' OR u.state='SEALED' AND u.attempt_id=%s)""",
                (project, artifact, revision, candidate),
            ).fetchone()
        if not row:
            raise KeyError("Published artifact revision does not exist")
        if digest(row["manifest"]) != row["manifest_sha256"]:
            raise ValueError("Artifact manifest checksum differs")
        return {**row["manifest"], "sha256": row["manifest_sha256"]}

    def readable_manifest(self, project, ref):
        artifact, revision = parse_ref(ref, project)
        with self._transaction(read=True):
            row = self.db.execute(
                """SELECT u.attempt_id FROM artifact_uploads u JOIN result_candidates c ON c.artifact_upload_id=u.id
                   JOIN artifact_manifests m ON m.digest=c.manifest_digest
                   WHERE (u.project_id,u.artifact_id,u.artifact_revision)=(%s,%s,%s) AND u.state='SEALED'
                     AND c.outcome='failed' AND m.manifest->>'attempt_id'=c.attempt_id AND m.manifest->>'pod_uid'=c.pod_uid""",
                (project, artifact, revision),
            ).fetchone()
            return self.resolve(project, ref, candidate=row[0] if row else None)

    def download(self, project, ref, path):
        with self._transaction(read=True):
            # Finish signing this version's last read ticket before an explicit retirement.
            self.db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,7319))", (ref,))
            manifest = self.readable_manifest(project, ref)
            name = relative(path)
            item = next((f for f in manifest["files"] if f["path"] == name), None)
            if item is None:
                raise KeyError("File is absent from the published revision")
            return self.objects.ticket("get_object", item["object_key"], self.ticket_seconds, VersionId=item["version_id"])
