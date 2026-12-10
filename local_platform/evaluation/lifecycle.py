"""Control-plane deletion and recovery, separate from frozen runtime identities.

Deletion is a tombstone, never evidence cleanup. One in-process mutation lock
serializes the injected facades; the existing execution/process locks fence
queued work and cleanup. Workers and historical readers retain original records.
"""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import threading

from fastapi import APIRouter, HTTPException

from local_platform.persistence.domain import local_statement
from local_platform.native.serde import now


TABLE = "evaluation_deletions"
DDL = f"CREATE TABLE IF NOT EXISTS {TABLE} (kind TEXT NOT NULL,id TEXT NOT NULL,deleted_at TEXT NOT NULL,PRIMARY KEY(kind,id))"
KINDS = {"protocol_execution": "protocol_executions", "robodojo_execution": "robodojo_executions",
         "maniskill_execution": "maniskill_executions", "simpler_execution": "simpler_executions",
         "robotwin_serial_execution": "robotwin_serial_executions",
         "robocasa_serial_execution": "robocasa_serial_executions",
         "libero_execution": "libero_executions"}
PLAN_KINDS = {"plan", "task_set"}
TERMINAL = {"succeeded", "failed", "cancelled"}
# Bump when the derived native header, stream fields or result metrics change.
NATIVE_LIST_VERSION = 1


@dataclass(frozen=True)
class ExecutionPreflight:
    definition: dict
    verification: object

    def check(self, current):
        if current != self.definition:
            raise HTTPException(409, "预检期间冻结执行身份改变，请重新检查")


class EvaluationLifecycle:
    def __init__(self, manager, plans, services):
        self.manager, self.store, self.plans = manager, manager.store, plans
        self.services, self.composed = services, None
        self.lock = threading.RLock()
        self.preflights = {}
        with self.store.lock, self.store.db:
            local_statement(self.store.db, DDL)
        with plans.connection(write=True) as db:
            local_statement(db, DDL)

    @contextmanager
    def mutation(self, service=None):
        # All public mutation entry points use this order. Historical GET and
        # worker dispatch must not acquire this lock under manager.proc_lock.
        with self.lock, getattr(service, "lock", nullcontext()), self.manager.proc_lock:
            yield

    @contextmanager
    def preflight(self, kind, identifier):
        key, cancelled = (kind, identifier), threading.Event()
        with self.lock:
            self.assert_available(kind, identifier)
            self.preflights.setdefault(key, set()).add(cancelled)
        try:
            yield cancelled
        finally:
            with self.lock:
                pending = self.preflights[key]
                pending.remove(cancelled)
                if not pending:
                    del self.preflights[key]

    def cancel_preflights(self, kind, identifier):
        # Called under the mutation lock after a valid cancellation request.
        for cancelled in self.preflights.get((kind, identifier), ()):
            cancelled.set()

    def deleted_at(self, kind, identifier):
        if kind in PLAN_KINDS:
            with self.plans.connection() as db:
                row = db.execute(f"SELECT deleted_at FROM {TABLE} WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        else:
            if kind not in KINDS:
                raise ValueError("Unknown evaluation lifecycle kind")
            with self.store.lock:
                row = self.store.db.execute(f"SELECT deleted_at FROM {TABLE} WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        return row[0] if row else None

    def assert_available(self, kind, identifier):
        if self.deleted_at(kind, identifier):
            raise HTTPException(409, "该评测方案或任务已删除，仅保留历史记录；请重新创建")

    def decorate(self, kind, value):
        value = deepcopy(value)
        stamp = self.deleted_at(kind, value["id"])
        value.update(deleted=stamp is not None, deleted_at=stamp)
        if stamp:
            value.update(can_execute=False, can_resume=False, can_cancel=False, execution_available=False)
            for stream in value.get("streams", []):
                stream.update(can_execute=False, can_resume=False, can_cancel=False)
        return value

    def _plan_dependencies(self, identifier):
        count, labels = 0, []
        with self.store.lock:
            for kind, service in self.services.items():
                table = KINDS[kind]
                expression = "e.plan_id" if kind == "protocol_execution" else "json_extract(e.document,'$.plan_id')"
                where = f"{expression}=? AND NOT EXISTS(SELECT 1 FROM {TABLE} d WHERE d.kind=? AND d.id=e.id)"
                count += self.store.db.execute(f"SELECT COUNT(*) FROM {table} e WHERE {where}", (identifier, kind)).fetchone()[0]
                rows = self.store.db.execute(f"SELECT e.id,COALESCE(json_extract(e.document,'$.name'),json_extract(e.document,'$.plan_name'),e.id) FROM {table} e WHERE {where} ORDER BY e.id LIMIT ?",
                                             (identifier, kind, max(0, 5 - len(labels)))).fetchall()
                labels.extend(f"{row[1]}（{row[0]}）" for row in rows)
        if self.composed is not None:
            with self.composed.connection() as db:
                where = "p.archived=0 AND EXISTS(SELECT 1 FROM sources s WHERE s.plan_id=p.id AND s.source_id=?)"
                count += db.execute(f"SELECT COUNT(*) FROM plans p WHERE {where}", (identifier,)).fetchone()[0]
                rows = db.execute(f"SELECT p.id,json_extract(p.document,'$.name') FROM plans p WHERE {where} ORDER BY p.id LIMIT ?",
                                  (identifier, max(0, 5 - len(labels)))).fetchall()
                labels.extend(f"组合方案 {row[1]}（{row[0]}）" for row in rows)
        if count:
            raise HTTPException(409, f"该方案仍被 {count} 个未删除评测任务或未归档组合方案引用，请先处理：" + "、".join(labels))

    def _assert_idle(self, kind, identifier, service):
        table = "protocol_case_attempts" if kind == "protocol_execution" else kind.replace("_execution", "_stream_runs")
        with self.store.lock:
            rows = self.store.db.execute(f"SELECT run_id,status FROM {table} WHERE execution_id=?", (identifier,)).fetchall()
        owners = [getattr(self.manager, attr, {}) for attr in
                  ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup")]
        if kind != "protocol_execution":
            owners.append(service._remote_active_runs())
        if any(row["status"] not in TERMINAL or any(row["run_id"] in owner for owner in owners) for row in rows):
            raise HTTPException(409, "任务仍在排队、执行或清理，请停止并等待进程退出后再删除")
        if kind == "protocol_execution":
            from local_platform.protocol_execution.history_controllers import controller_summary
            if controller_summary(service, identifier)["active"]:
                raise HTTPException(409, "任务控制器仍在执行或清理，不能删除评测任务")
        if kind != "protocol_execution":
            for stream in service.get(identifier)["streams"]:
                state = stream["state"]
                if (state.get("active_seed") is not None or state.get("active_attempt_id") is not None
                        or state.get("halt_reason") == "cleanup_error"):
                    raise HTTPException(409, "任务仍有活动候选或未完成的执行清理，不能删除")

    def delete(self, kind, identifier):
        service = self.services.get(kind)
        with self.mutation(service):
            stamp = self.deleted_at(kind, identifier)
            if stamp is None:
                if kind in PLAN_KINDS:
                    self.plans.get(identifier, kind=kind)
                    if kind == "plan":
                        self._plan_dependencies(identifier)
                    stamp = now()
                    with self.plans.connection(write=True) as db:
                        db.execute(f"INSERT INTO {TABLE} VALUES(?,?,?)", (kind, identifier, stamp))
                else:
                    service._load(identifier)  # Verify existence and immutable identity.
                    self._assert_idle(kind, identifier, service)
                    stamp = now()
                    with self.store.lock, self.store.db:
                        self.store.db.execute(f"INSERT INTO {TABLE} VALUES(?,?,?)", (kind, identifier, stamp))
            return {"id": identifier, "deleted": True, "deleted_at": stamp, "retained_runs": True}

    def bind_composed(self, service):
        self.composed = service
        service.lifecycle = self
        return _ComposedFacade(self, service)


class _Facade:
    def __init__(self, lifecycle, service):
        self.lifecycle, self.service = lifecycle, service

    def __getattr__(self, name):
        return getattr(self.service, name)


class PlanFacade(_Facade):
    def header(self, identifier):
        record = self.service.header(identifier)
        return {**record, "deleted": bool(self.lifecycle.deleted_at("plan", identifier))}

    def get(self, identifier, *, kind="plan", full=False):
        return self.lifecycle.decorate(kind, self.service.get(identifier, kind=kind, full=full))

    def list(self, *, kind="plan", offset=0, limit=50, archived=None, protocol_ids=None):
        page = self.service._list_records(
            kind, offset, limit, archived, protocol_ids,
            visibility=f"NOT EXISTS(SELECT 1 FROM {TABLE} d WHERE d.kind=r.kind AND d.id=r.id)",
        )
        return {**page, "items": [dict(item, deleted=False, deleted_at=None) for item in page["items"]]}

    def _key_available(self, scope, key, kind):
        if key is not None:
            with self.service.connection() as db:
                row = db.execute("SELECT record_id FROM idempotency WHERE scope=? AND key=?", (scope, key)).fetchone()
            if row:
                self.lifecycle.assert_available(kind, row[0])

    def create(self, payload, idempotency_key=None, *, kind="plan"):
        with self.lifecycle.mutation():
            self._key_available(kind + ":create", idempotency_key, kind)
            source = payload.get("source")
            if source:
                self.lifecycle.assert_available(source["kind"], source["id"])
            result = self.service.create(payload, idempotency_key, kind=kind)
            return self.lifecycle.decorate(kind, result)

    def copy(self, identifier, name, idempotency_key=None, *, kind="plan"):
        with self.lifecycle.mutation():
            self.lifecycle.assert_available(kind, identifier)
            self._key_available(kind + ":copy:" + identifier, idempotency_key, kind)
            return self.lifecycle.decorate(kind, self.service.copy(identifier, name, idempotency_key, kind=kind))

    def archive(self, identifier, archived=True, *, kind="plan"):
        with self.lifecycle.mutation():
            self.lifecycle.assert_available(kind, identifier)
            return self.lifecycle.decorate(kind, self.service.archive(identifier, archived, kind=kind))


class ExecutionRecordsFacade(_Facade):
    def __init__(self, lifecycle, service, kind):
        super().__init__(lifecycle, service)
        self.kind, self.table = kind, KINDS[kind]

    def get(self, identifier):
        return self.lifecycle.decorate(self.kind, self.service.get(identifier))

    def list(self, *, plan_id=None, offset=0, limit=50):
        if self.kind != "protocol_execution":
            return self.service.list_summaries(self.kind, plan_id=plan_id, offset=offset, limit=limit)
        with self.lifecycle.lock:
            return self._list(plan_id=plan_id, offset=offset, limit=limit)

    def _list(self, *, plan_id=None, offset=0, limit=50):
        self.lifecycle.plans._page(offset, limit, 100)
        where, args = f"NOT EXISTS(SELECT 1 FROM {TABLE} d WHERE d.kind=? AND d.id=e.id)", [self.kind]
        if plan_id is not None:
            where += " AND e.plan_id=?"
            args.append(plan_id)
        with self.service.store.lock:
            total = self.service.store.db.execute(f"SELECT COUNT(*) FROM {self.table} e WHERE " + where, args).fetchone()[0]
            rows = self.service.store.db.execute(f"SELECT e.id FROM {self.table} e WHERE " + where +
                    " ORDER BY e.created_at DESC,e.id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        items = [self.get(row[0]) for row in rows]
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def cancel(self, identifier):
        with self.lifecycle.mutation(self.service):
            self.lifecycle.assert_available(self.kind, identifier)
            return self.lifecycle.decorate(self.kind, self.service.cancel(identifier))


class ExecutionFacade(ExecutionRecordsFacade):
    def __init__(self, lifecycle, service, kind):
        super().__init__(lifecycle, service, kind)
        ns = service.namespace
        db = service.store.db
        with service.store.lock, db:
            local_statement(db, """CREATE TABLE IF NOT EXISTS native_list_versions
                       (namespace TEXT PRIMARY KEY, version INTEGER NOT NULL)""")
            version = db.execute("SELECT version FROM native_list_versions WHERE namespace=?", (ns,)).fetchone()
            if version is None or version[0] != NATIVE_LIST_VERSION:
                db.execute(f"DELETE FROM {ns}_list_results")
                db.execute(f"DELETE FROM {ns}_list_definitions")
                db.execute("INSERT INTO native_list_versions VALUES(?,?) ON CONFLICT(namespace) DO UPDATE SET version=excluded.version", (ns, NATIVE_LIST_VERSION))

    def release_warmup_check(self, identifier, key):
        cluster = self.lifecycle.manager.cluster_execution
        checks = getattr(cluster, "native_checks", None)
        if checks is None or not key:
            raise HTTPException(409, "缺少预检选择凭据")
        return checks.release_selection(identifier, self.service, key)

    def model_options(self, *, model_catalog=None):
        if model_catalog is not None:
            return {"items": model_catalog(self.service)}
        cluster = self.lifecycle.manager.cluster_execution
        if not self.service.image_policy_catalog or cluster is None:
            return {"items": self.service.option_models()}
        try:
            return {"items": cluster.native_models(self.service)}
        except HTTPException as error:
            if error.status_code != 503:
                raise
            return {"items": [], "error": error.detail}

    def options(self, *, offset=0, limit=50, defer_models=False, model_catalog=None):
        raw = self.service
        separate_catalog = model_catalog is not None or (
            raw.image_policy_catalog and (defer_models or self.lifecycle.manager.cluster_execution is not None))
        if not separate_catalog:
            return raw.options(offset=offset, limit=limit)
        page = raw.plans.list(offset=offset, limit=limit, archived=False, protocol_ids=raw.protocol_ids)
        plans = [{"id": row["id"], "name": row["name"], "protocol_id": row["plan"]["protocol"]["id"],
                  "archived": row["archived"]} for row in page["items"]]
        return {"plans": {**page, "items": plans}, "protocol_ids": sorted(raw.protocol_ids),
                "execution_profile": raw.profile, "retry_rule": raw.retry_rule, **raw.disclosure,
                "capacity": raw.manager.compute_lock.snapshot(),
                "models": {"items": [], "deferred": True} if defer_models else self.model_options(model_catalog=model_catalog)}

    def preview(self, payload, **options):
        with self.lifecycle.lock:
            self.lifecycle.assert_available("plan", payload["plan_id"])
        result = self.service.preview(payload, **options)
        with self.lifecycle.lock:
            self.lifecycle.assert_available("plan", payload["plan_id"])
        return result

    def _create_key(self, key):
        with self.service.store.lock:
            old = self.service.store.db.execute(
                f"SELECT execution_id FROM {self.kind}_keys WHERE key=?", (key,)).fetchone() if key else None
        if old:
            self.lifecycle.assert_available(self.kind, old[0])
        return old

    def create(self, payload, key=None, *, check_id=None):
        # Idempotent reads do not probe a runtime again. Creation probes run
        # outside control locks, then commit against the current lifecycle.
        with self.lifecycle.mutation(self.service):
            self.lifecycle.assert_available("plan", payload["plan_id"])
            if self._create_key(key):
                return self.lifecycle.decorate(self.kind, self.service.create(payload, key))
        prepared = self.service._build(payload, **({"check_id": check_id} if check_id else {}))
        with self.lifecycle.mutation(self.service):
            self.lifecycle.assert_available("plan", payload["plan_id"])
            if self.service.plans.header(payload["plan_id"])["archived"]:
                raise HTTPException(409, "预检期间方案已归档，不能创建执行绑定")
            self._create_key(key)
            return self.lifecycle.decorate(self.kind, self.service.create(payload, key, _prepared=prepared))

    def _mutate(self, method, identifier, *args, **kwargs):
        self.lifecycle.assert_available(self.kind, identifier)
        value = self.service._load(identifier)
        self.lifecycle.assert_available("plan", value["plan_id"])
        retry_attempts = None
        if method == "enqueue":
            args = (args[0], self.service.run_budget(value, args[1]))
        elif method in {"enqueue_pending", "retry_failed"}:
            args = (self.service.run_budget(value, args[0]),)
        if method == "retry_failed":
            with self.lifecycle.mutation(self.service):
                self.lifecycle.assert_available(self.kind, identifier)
                self.lifecycle.assert_available("plan", value["plan_id"])
                retry_attempts = {}
                remote_streams = self.service._remote_active_streams()
                for stream in value["streams"]:
                    latest = self.service._latest(stream["stream_id"])
                    if latest and latest["status"] in {"failed", "cancelled"} and not self.service._active(latest, remote_streams):
                        retry_attempts[stream["stream_id"]] = latest["run_id"]
                if not retry_attempts:
                    return self.get(identifier)
        # Cancellation must not wait for native probes.
        preflight = method != "cancel"
        guard = self.lifecycle.preflight(self.kind, identifier) if preflight else nullcontext(None)
        with guard as cancelled:
            prepared = kwargs.pop("_preflight", None)
            if preflight:
                if prepared is None:
                    prepared = ExecutionPreflight(value, self.service._verify(value))
                else:
                    prepared.check(value)
            with self.lifecycle.mutation(self.service):
                self.lifecycle.assert_available(self.kind, identifier)
                self.lifecycle.assert_available("plan", value["plan_id"])
                if preflight:
                    if cancelled.is_set():
                        raise HTTPException(409, "预检期间已取消评测，本次不再派发")
                    if self.service.plans.get(value["plan_id"])["archived"] or self.lifecycle.manager.stop.is_set():
                        raise HTTPException(409, "方案已归档或平台正在停止，不能派发评测")
                    kwargs["_preflight"] = prepared
                if method == "retry_failed":
                    result = self._queue_failed(value, args[0], retry_attempts, prepared)
                else:
                    result = getattr(self.service, method)(identifier, *args, **kwargs)
                if method == "cancel" and kwargs.get("run_id") is None:
                    self.lifecycle.cancel_preflights(self.kind, identifier)
                return self.lifecycle.decorate(self.kind, result)

    def _queue_failed(self, value, budget, attempts, preflight):
        """Commit the reviewed attempt set atomically after one full preflight."""
        preflight.check(self.service._load(value["id"]))
        streams = []
        remote_streams = self.service._remote_active_streams()
        for stream in value["streams"]:
            expected = attempts.get(stream["stream_id"])
            if expected is None:
                continue
            latest = self.service._latest(stream["stream_id"])
            if (latest is None or latest["run_id"] != expected
                    or latest["status"] not in {"failed", "cancelled"} or self.service._active(latest, remote_streams)):
                raise HTTPException(409, "预检期间配置尝试已变化，请刷新后重新选择重试")
            self.service.assert_stopped(expected)
            streams.append(stream)
        return self.service._queue_streams(value, streams, budget)

    def retry_failed(self, identifier, budget):
        return self._mutate("retry_failed", identifier, budget)

    def execute(self, identifier, *, _preflight=None):
        return self._mutate("execute", identifier, _preflight=_preflight)

    def resume(self, identifier, *, _preflight=None):
        return self._mutate("resume", identifier, _preflight=_preflight)

    def warmup_status(self, identifier, stream_id, run_id, *, submit=False, browser_timing=None):
        if not submit:
            return self.service.warmup_status(identifier, stream_id, run_id)
        with self.lifecycle.mutation(self.service):
            self.lifecycle.assert_available(self.kind, identifier)
            self.lifecycle.assert_available("plan", self.service._load(identifier)["plan_id"])
            return self.service.warmup_status(identifier, stream_id, run_id, submit=True, browser_timing=browser_timing)

    def enqueue(self, identifier, stream_id, budget, *, resume=False, _preflight=None, prepare=False):
        options = {"prepare": True} if prepare else {}
        return self._mutate("enqueue", identifier, stream_id, budget, resume=resume, _preflight=_preflight, **options)

    def enqueue_pending(self, identifier, budget, *, _preflight=None):
        return self._mutate("enqueue_pending", identifier, budget, _preflight=_preflight)

    def cancel(self, identifier, *args, run_id=None):
        options = {"run_id": run_id} if run_id is not None else {}
        return self._mutate("cancel", identifier, *args, **options)


class _ComposedFacade(_Facade):
    def archive(self, identifier, archived=True):
        with self.lifecycle.lock:
            if archived is False:
                definition = self.service.get(identifier)
                for member in definition["members"]:
                    self.lifecycle.assert_available("plan", member["source"]["plan_id"])
            return self.service.archive(identifier, archived)


def bind_evaluation_lifecycle(manager, plans, **services):
    """Wrap each given execution service (keyed by ``KINDS``) in the shared lifecycle.

    Returns the lifecycle, the plan facade and the wrapped services by kind.
    """
    unknown = set(services) - set(KINDS)
    if unknown:
        raise ValueError("Unknown evaluation lifecycle kinds: " + ", ".join(sorted(unknown)))
    present = {kind: service for kind, service in services.items() if service is not None}
    lifecycle = EvaluationLifecycle(manager, plans, present)
    facade = PlanFacade(lifecycle, plans)
    wrapped = {}
    for kind, service in present.items():
        service.plans = facade
        facade_type = ExecutionRecordsFacade if kind == "protocol_execution" else ExecutionFacade
        wrapped[kind] = facade_type(lifecycle, service, kind)
    return lifecycle, facade, wrapped


def mount_evaluation_lifecycle_api(app, lifecycle):
    router = APIRouter(tags=["evaluation-lifecycle"])
    def endpoint(kind):
        def delete(identifier: str):
            return lifecycle.delete(kind, identifier)
        return delete
    for path, kind in (("protocol-plans", "plan"), ("protocol-task-sets", "task_set"),
                       ("protocol-executions", "protocol_execution"), ("robodojo-executions", "robodojo_execution"),
                       ("maniskill-executions", "maniskill_execution"), ("simpler-executions", "simpler_execution"),
                       ("robotwin-serial-executions", "robotwin_serial_execution"),
                       ("robocasa-serial-executions", "robocasa_serial_execution"),
                       ("libero-executions", "libero_execution")):
        router.add_api_route("/api/" + path + "/{identifier}", endpoint(kind), methods=["DELETE"])
    app.include_router(router)
