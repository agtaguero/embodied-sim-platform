"""Read and coalesce target-image display checks across public API replicas."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from local_platform.persistence.business_queue import BusinessQueue
from local_platform.execution_errors import AttemptFenced
from local_platform.persistence.postgres import connect
from local_platform.read_cache import ReadCache
from .models import document_digest
from .runner import RemoteHandle, RemoteWorkerRunner


TERMINAL = {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED"}


def _object_access_denied(exc):
    # PVC-only deployments do not depend on the S3 client.
    response = getattr(exc, "response", None)
    if not isinstance(response, dict) or response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 403:
        return False
    from botocore.exceptions import ClientError
    return isinstance(exc, ClientError)


class DisplayProbes:
    """Display checks have their own task receipts and never authorize execution."""

    def __init__(self, cluster):
        self.runner = RemoteWorkerRunner(cluster)
        self.store = cluster.executor.store
        self.results = ReadCache(max_entries=16)

    def _latest(self, scope, prefix):
        with self.store.unit_of_work(read_only=True):
            return self.store.db.execute(
                """SELECT id,status,source_id,current_attempt_id,stop_reason,created_at,updated_at,
                   coalesce(finalize_deadline_at,run_deadline_at,startup_deadline_at,queue_deadline_at) AS deadline,
                   EXISTS(SELECT 1 FROM publications p WHERE p.task_id=t.id
                     AND p.attempt_id=t.current_attempt_id AND p.result_slot='execution-output') AS published
                   FROM tasks t WHERE project_id='default' AND scope=%s AND source_id LIKE %s
                   ORDER BY created_at DESC,id DESC LIMIT 1""", (scope, prefix + "%")
            ).fetchone()

    def _admit(self, scope, prefix, seen_id, handler, invocation, profile):
        # Only duplicate requests for this display fingerprint share a lock. No
        # authority, task or queue row is held while the empty input is sealed.
        with connect(self.store.database.credential) as election, election.transaction():
            election.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (prefix,))
            current = self._latest(scope, prefix)
            if current and (current["id"] != seen_id or current["status"] not in TERMINAL):
                return current
            source = prefix + uuid4().hex
            with BusinessQueue(self.store).reserve("task:" + scope, source,
                        queue_wait_seconds=profile.budget("queue_wait_seconds", None)):
                self.runner.accept_object_task(scope, source, handler, invocation, profile, {})
            return self._latest(scope, prefix)

    def observe(self, scope, handler, invocation, *, route, fingerprint=None, start=False, refresh=False, max_age=None):
        if handler not in {"runtime.probe", "capture.catalog", "generation.catalog", "dataset.export_capabilities"}:
            raise ValueError("This handler is not a read-only display check")
        profile = self.runner.executor.resolve_profile(route, handler)
        fixed_handlers = {"capture.catalog", "generation.catalog", "dataset.export_capabilities"}
        fixed = self.runner.configuration.immutable_input_identity(profile) if handler in fixed_handlers else None
        identity = [scope, route, handler, invocation, profile.sha256, fingerprint]
        if fixed is not None:
            identity.append(fixed)
        prefix = "display-" + document_digest(identity) + "-"
        task = self._latest(scope, prefix)
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(task["updated_at"])).total_seconds() if task else 0
        fixed_publication = fixed is not None and task and task["status"] == "SUCCEEDED" and task["published"]
        result = None
        read_denied = False
        expired = max_age is not None and age > max_age
        if fixed_publication and expired and handler == "dataset.export_capabilities" and not (start and refresh):
            try:
                result = self._result(task, profile, invocation)
                reader = result["lerobot_v3"]
                # Older negative reports could also mean the reader was interrupted.
                fixed_publication = reader["available"] is True or (
                    reader["available"] is False and reader.get("probe_outcome") in {
                        "interpreter_missing", "interpreter_symlink_loop",
                    }
                )
            except Exception as exc:
                read_denied = _object_access_denied(exc)
                if not read_denied and (not start or not isinstance(exc, (OSError, KeyError, ValueError, AttemptFenced))):
                    raise
                result, fixed_publication = None, False
        stale = expired and not fixed_publication
        if start and not read_denied and (task is None or task["status"] in TERMINAL and (refresh or stale)):
            task = self._admit(scope, prefix, task["id"] if task else None, handler, invocation, profile)
            result, stale = None, False
        if not task:
            return {}, None
        phase = task["status"]
        error = "对象存储拒绝读取已发布的导出检查，请核对项目读取权限" if read_denied else None
        if phase in {"FAILED", "EXPIRED", "CANCELLED"} or (
            phase == "RECOVERY_REQUIRED" and task["stop_reason"] not in {"STOP_AFTER_COMPLETE", "FINALIZE_DEADLINE"}
        ):
            error = task["stop_reason"] or phase
        if phase == "SUCCEEDED" and not task["published"]:
            error = "已结束的检查缺少已发布结果"
        info = {"task_id": task["id"], "attempt_id": task["current_attempt_id"], "phase": phase,
                "refreshing": phase not in TERMINAL and not error, "error": error, "deadline_at": task["deadline"],
                "checked_at": task["updated_at"] if phase == "SUCCEEDED" and not error else None}
        if phase != "SUCCEEDED" or error:
            return info, None
        info["stale"] = bool(stale)
        return info, result if result is not None else self._result(task, profile, invocation)

    def _result(self, task, profile, invocation):
        attempt = self.store.get(task["current_attempt_id"])
        handle = RemoteHandle(self.runner, attempt)
        handle.assert_current(require_completed=True)
        if attempt["envelope"]["profile_sha256"] != profile.sha256 or attempt["envelope"]["payload"]["invocation"] != invocation:
            raise ValueError("Published display check differs from its requested image or invocation")

        def load():
            with self.runner.verify(handle, attempt) as verified:
                return verified.result

        return deepcopy(self.results.get((task["id"], attempt["attempt_id"], attempt["result_sha256"]), load))
