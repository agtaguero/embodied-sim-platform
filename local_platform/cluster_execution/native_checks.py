"""Persistent native preflight receipts backed by the project's normal task queue."""
from contextlib import nullcontext
import hashlib
import logging
import json
from uuid import uuid4

from fastapi import HTTPException

from local_platform.execution_errors import AttemptConflict, AttemptFenced, ReplicaCacheStateError
from local_platform.persistence.business_queue import BusinessQueue, admission_errors
from .artifact_store.sealed_files import SealedFiles
from .artifacts import canonical, digest
from .models import document_digest
from .recipe_freeze import target_lock
from .runner import RemoteWorkerRunner

SCOPE = "native_preflight"
HANDLER = "service.native_preflight"
FAILED = {"FAILED", "CANCELLED", "EXPIRED", "RECOVERY_REQUIRED"}


def _eligible(task):
    return task["status"] not in FAILED and task["desired_state"] == "RUN"


class NativeChecks:
    def __init__(self, cluster):
        self.runner = RemoteWorkerRunner(cluster)
        self.store = cluster.executor.store

    @staticmethod
    def namespace(service):
        return "native-check-" + service.namespace + "-"

    def row(self, identifier, service):
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute(
                """SELECT t.* FROM tasks t WHERE t.id=%s AND t.project_id='default' AND t.scope=%s
                   AND EXISTS (SELECT 1 FROM submissions s WHERE s.task_id=t.id AND s.operation=%s)""",
                (identifier, SCOPE, "native-check:" + service.namespace),
            ).fetchone()
            if row is None or not row["source_id"].startswith(self.namespace(service)):
                raise HTTPException(404, "原生校验不存在")
            return row

    def release_selection(self, identifier, service, key):
        task = self.row(identifier, service)
        operation = "native-check:" + service.namespace
        withdrawn = "withdraw:" + operation
        target = task["source_id"].removeprefix(self.namespace(service)).rsplit("-", 1)[0]
        # Elect new owners and withdraw on the same immutable input. One browser
        # cannot stop another browser's preflight, including across API replicas.
        with target_lock(self.store, target), self.store.unit_of_work() as work:
            task = work.tasks.get(identifier, lock=True)
            rows = self.store.db.execute("""SELECT operation,key FROM submissions
                WHERE task_id=%s AND project_id='default' AND actor_id='team' AND operation IN (%s,%s)""",
                (identifier, operation, withdrawn)).fetchall()
            owners = {r["key"] for r in rows if r["operation"] == operation}
            if key not in owners:
                raise HTTPException(409, "预检与此次方案选择不符")
            remaining = owners - {r["key"] for r in rows if r["operation"] == withdrawn}
            if key in remaining and task["status"] in {"QUEUED", "STARTING", "RUNNING"}:
                self.store.db.execute("""INSERT INTO submissions(project_id,actor_id,operation,key,request_digest,task_id,receipt)
                    SELECT project_id,actor_id,%s,key,request_digest,task_id,'{"released":true}'::jsonb
                    FROM submissions WHERE task_id=%s AND project_id='default' AND actor_id='team' AND operation=%s AND key=%s""",
                    (withdrawn, identifier, operation, key))
                if remaining == {key}:
                    work.tasks.cancel(identifier, project="default", actor="team", key=key,
                                      expected_revision=task["revision"], operation="release-native-check",
                                      reason="USER_CANCELLED")
        return {"released": True}

    def request(self, task, service):
        """Recover only the original form fields from this project's sealed input."""
        payload = json.loads(task["spec"])["payload"]
        repo = self.runner.executor.artifacts
        revision = repo.resolve("default", payload["artifact_ref"])
        if revision["sha256"] != payload["artifact_manifest_sha256"]:
            raise AttemptFenced("原生校验输入版本已变化")
        raw = SealedFiles(repo.objects, revision["files"]).read("files/preflight.json", 64 * 1024**2)
        document = json.loads(raw)
        if document["schema"] != "cluster-native-preflight.v1" or document["source"] != service.source:
            raise AttemptFenced("原生校验来源与执行入口不符")
        return service.Create.model_validate(document["inputs"]).model_dump()

    def _latest(self, prefix, operation):
        with self.store.unit_of_work(read_only=True):
            return self.store.db.execute(
                """SELECT t.* FROM tasks t WHERE t.project_id='default' AND t.scope=%s AND starts_with(t.source_id,%s)
                   AND EXISTS (SELECT 1 FROM submissions s WHERE s.task_id=t.id AND s.operation=%s)
                   ORDER BY t.created_at DESC,t.id DESC LIMIT 1""",
                (SCOPE, prefix, operation),
            ).fetchone()

    def _key_task(self, operation, key):
        if key is None:
            return None
        with self.store.unit_of_work(read_only=True):
            return self.store.db.execute(
                """SELECT t.* FROM submissions s JOIN tasks t ON t.id=s.task_id
                   WHERE s.project_id='default' AND s.actor_id='team' AND s.operation=%s AND s.key=%s""",
                (operation, key),
            ).fetchone()

    def completed_with_another_name(self, service, profile, invocation, inputs, immutable, request, document, key):
        """Reuse a completed check behind a previous execution when only its display name changes."""
        # The execution is only a lookup hint. select() checks the original bundle, current
        # model qualification, live request, published result, and reclaimed worker again.
        fields = {k: v for k, v in request.items() if k != "name"}
        operation = "native-check:" + service.namespace
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(422, "校验幂等键长度应为 1–128")
        identity = ("default", "team", operation, key)
        fingerprint = digest(["native-preflight-display.v1", profile.id, profile.sha256, immutable,
                              self.runner.configuration.callback_url.rstrip("/"), invocation,
                              {name: hashlib.sha256(raw).hexdigest() for name, raw in inputs.items()}])
        replay = None
        if key is not None:
            with self.store.unit_of_work(read_only=True):
                replay = self.store.db.execute(
                    """SELECT t.id,t.spec_digest,s.request_digest FROM submissions s JOIN tasks t ON t.id=s.task_id
                       WHERE s.project_id=%s AND s.actor_id=%s AND s.operation=%s AND s.key=%s""", identity).fetchone()
            if replay:
                if replay["request_digest"] == replay["spec_digest"]:
                    return None  # A normal queued command is replayed by select().
                if replay["request_digest"] != fingerprint:
                    raise HTTPException(409, "IDEMPOTENCY_CONFLICT", headers={"Idempotency-Status": "terminal"})
        task = self.row(replay["id"], service) if replay else self._completed_execution(service, profile, request, fields)
        if task is None:
            return None
        try:
            original = self.request(task, service)
            if original == request or {k: v for k, v in original.items() if k != "name"} != fields:
                return None
            historical = {**inputs, "preflight.json": canonical({**document, "inputs": original})}
            _, completion = self.select(service, profile, invocation, historical, immutable, request, required=task["id"])
        except ReplicaCacheStateError:
            raise
        except HTTPException as exc:
            if replay or exc.status_code not in (404, 409, 503):
                raise
            logging.getLogger(__name__).info("Display-name lookup rejected for %s: HTTP %d", task["id"], exc.status_code)
            return None
        except (AttemptFenced, OSError, KeyError, ValueError) as error:
            if replay:
                raise AttemptFenced("已关联的原生校验结果无法核验")
            logging.getLogger(__name__).info("Display-name lookup unavailable for %s (%s)", task["id"], type(error).__name__)
            return None
        if key is not None:
            try:
                with self.store.unit_of_work() as work:
                    work.tasks.attach_completed(identity, fingerprint, task["id"], task["current_attempt_id"])
            except AttemptConflict as exc:
                raise HTTPException(409, str(exc), headers={"Idempotency-Status": "terminal"}) from exc
        return task, completion

    def _completed_execution(self, service, profile, request, fields):
        with self.store.unit_of_work(read_only=True):
            task = self.store.db.execute(
                f"""SELECT t.* FROM sim_runs.{service.namespace}_list_definitions d
                    JOIN sim_runs.{service.namespace}_executions e ON e.id=d.id
                    JOIN remote_attempts a ON a.attempt_id=e.document::jsonb#>>'{{cluster,preflight_attempt_id}}'
                    JOIN tasks t ON t.id=a.task_id AND t.current_attempt_id=a.attempt_id
                    WHERE d.plan_id=%s AND e.document::jsonb#>>'{{cluster,profile_sha256}}'=%s
                      AND ((e.document::jsonb#>'{{cluster,preflight_request}}') - 'name')=%s::jsonb
                      AND e.document::jsonb#>>'{{cluster,preflight_request,name}}' IS DISTINCT FROM %s
                      AND EXISTS (SELECT 1 FROM submissions s WHERE s.task_id=t.id AND s.operation=%s)
                      AND t.project_id='default' AND t.scope=%s AND t.status='SUCCEEDED' AND t.desired_state='RUN'
                    ORDER BY e.created_at DESC,e.id DESC LIMIT 1""",
                (request["plan_id"], profile.sha256, json.dumps(fields), request.get("name"), "native-check:" + service.namespace, SCOPE),
            ).fetchone()
        return task

    def select(self, service, profile, invocation, inputs, immutable, request, *, key=None, required=None):
        """Coalesce only equal immutable invocations. A new key may retry a terminal failure."""
        inventory = digest([{"path": name, "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                            for name, raw in sorted(inputs.items())])
        identity = digest([service.source, HANDLER, profile.id, profile.image, profile.sha256, immutable,
                           self.runner.configuration.callback_url.rstrip("/"), invocation, inventory])
        prefix = self.namespace(service) + identity + "-"
        operation = "native-check:" + service.namespace
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(422, "校验幂等键长度应为 1–128")
        def candidate():
            keyed = self._key_task(operation, key)
            row = self.row(required, service) if required is not None else keyed or self._latest(prefix, operation)
            return keyed is not None, row

        while True:
            keyed, row = candidate()
            if row and not row["source_id"].startswith(prefix):
                raise HTTPException(409, "原生校验的计划、输入或执行资格已变化",
                                    headers={"Idempotency-Status": "terminal"} if keyed else None)
            reuse = row and (required is not None or keyed or _eligible(row))
            completion = publication = failure = None
            if reuse:
                existing = json.loads(row["spec"])
                payload = existing["payload"]
                if payload["input_manifest_sha256"] != inventory or payload["invocation"] != invocation:
                    raise AttemptFenced("原生校验的冻结输入清单不一致")
                live = self.runner.executor.frozen_request(handler=HANDLER, payload=payload, profile_id=profile.id)
                if document_digest(live) != document_digest(existing):
                    raise AttemptFenced("原生校验的冻结请求与当前可信配置不一致")
                if row["status"] == "SUCCEEDED":
                    publication = self._published(row["id"], row["current_attempt_id"])
                    try:
                        completion = self.verified(service, row, profile, request)
                    except ReplicaCacheStateError:
                        raise
                    except (AttemptFenced, ValueError, FileNotFoundError, KeyError) as exc:
                        failure = exc
                        reuse = False
            # The sealed read owns no election transaction. Select again before attaching a key
            # or electing a replacement: a cancellation, publication or competing election can win.
            with target_lock(self.store, identity) if required is None else nullcontext():
                if candidate() != (keyed, row):
                    continue
                if row and row["status"] == "SUCCEEDED" and (completion is not None or failure is not None):
                    if self._published(row["id"], row["current_attempt_id"]) != publication:
                        continue
                if failure is not None and (required is not None or keyed):
                    if isinstance(failure, KeyError):
                        raise AttemptFenced("原生校验的当前尝试或封存版本缺失") from failure
                    raise failure
                if reuse and (not key or keyed or required is not None):
                    return row, completion
                source = row["source_id"] if reuse else prefix + uuid4().hex[:16]
                try:
                    reserve = nullcontext() if reuse else BusinessQueue(self.store).reserve(
                        "task:" + SCOPE, source, queue_wait_seconds=profile.budget("queue_wait_seconds", None)
                    )
                    with admission_errors(), reserve:
                        if not reuse:
                            live = self.runner.freeze_object_request(HANDLER, invocation, profile, inputs)
                        with self.store.unit_of_work() as work:
                            accepted = work.tasks.accept("default", "team", key or source, SCOPE, source, live, operation=operation)
                    return self.row(accepted["task_id"], service), completion
                except AttemptConflict as exc:
                    raise HTTPException(409, str(exc), headers={"Idempotency-Status": "terminal"}
                                        if str(exc) == "IDEMPOTENCY_CONFLICT" else None) from exc

    @staticmethod
    def receipt(row, request):
        return {"kind": "native_preflight_check", "id": row["id"], "status": row["status"],
                "revision": row["revision"], "attempt_id": row["current_attempt_id"], "request": request,
                "error": row["stop_reason"], "created_at": row["created_at"]}

    def verified(self, service, task, profile, request):
        """Only the latest, reclaimed attempt with a committed publication can authorize freezing."""
        if not _eligible(task):
            raise HTTPException(409, task["stop_reason"] or "原生校验已失败或取消")
        if task["status"] == "SUCCEEDED" and not self._published(task["id"], task["current_attempt_id"]):
            raise AttemptFenced("原生校验缺少当前尝试的已发布结果")
        handle = self.runner._bound_handle(task["id"], "bundle")
        with handle.wait(cancelled=service.manager.stop.is_set) as verified:
            handle.assert_current(require_completed=True)
            if not self._published(task["id"], handle.attempt_id):
                raise AttemptFenced("原生校验缺少当前尝试的已发布结果")
            return verified_preflight(verified, profile, request)

    def _published(self, task_id, attempt_id):
        with self.store.unit_of_work(read_only=True):
            return self.store.db.execute(
                """SELECT p.manifest_digest,p.commit_revision FROM publications p
                   JOIN tasks t ON t.id=p.task_id AND t.current_attempt_id=p.attempt_id
                   WHERE t.project_id='default' AND t.status='SUCCEEDED' AND t.desired_state='RUN'
                   AND p.task_id=%s AND p.attempt_id=%s AND p.result_slot='execution-output'""",
                (task_id, attempt_id),
            ).fetchone()


def verified_preflight(verified, profile, request):
    result, cloud = verified.result.get("preflight"), verified.result.get("cluster")
    if (not isinstance(result, dict) or not isinstance(cloud, dict) or cloud.get("profile_id") != profile.id
            or cloud.get("profile_sha256") != profile.sha256 or cloud.get("image_digest") != profile.image):
        raise AttemptFenced("Remote preflight must use the native execution profile")
    return result, {**cloud, "preflight_attempt_id": verified.attempt["attempt_id"],
                    "preflight_request": request, "preflight_result_sha256": verified.attempt["result_sha256"]}
