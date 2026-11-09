"""Control-plane deletion, separate from immutable evaluation/runtime identities.

Deletion is a tombstone, never evidence cleanup. One in-process mutation lock
serializes the injected facades; the existing execution/process locks fence
queued work and cleanup. Workers and historical readers retain original records.
"""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import threading

from fastapi import APIRouter, HTTPException

from .model_control import now
from .evaluation_protocols import digest


TABLE = "evaluation_deletions"
DDL = f"CREATE TABLE IF NOT EXISTS {TABLE} (kind TEXT NOT NULL,id TEXT NOT NULL,deleted_at TEXT NOT NULL,PRIMARY KEY(kind,id))"
KINDS = {"protocol_execution": "protocol_executions", "robotwin_execution": "robotwin_executions",
         "robocasa_execution": "robocasa_executions", "robodojo_execution": "robodojo_executions",
         "maniskill_execution": "maniskill_executions", "simpler_execution": "simpler_executions",
         "robotwin_serial_execution": "robotwin_serial_executions",
         "robocasa_serial_execution": "robocasa_serial_executions",
         "libero_execution": "libero_executions"}
PLAN_KINDS = {"plan", "task_set"}
TERMINAL = {"succeeded", "failed", "cancelled"}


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
            self.store.db.execute(DDL)
        with plans.connection(write=True) as db:
            db.execute(DDL)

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
        if any(row["status"] not in TERMINAL or any(row["run_id"] in owner for owner in owners) for row in rows):
            raise HTTPException(409, "任务仍在排队、执行或清理，请停止并等待进程退出后再删除")
        if kind == "protocol_execution":
            from .protocol_execution.task_service import controller_summary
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
    def get(self, identifier, *, kind="plan", full=False):
        return self.lifecycle.decorate(kind, self.service.get(identifier, kind=kind, full=full))

    def list(self, *, kind="plan", offset=0, limit=50, archived=None):
        self.service._kind(kind)
        self.service._page(offset, limit, 100)
        where, args = f"r.kind=? AND NOT EXISTS(SELECT 1 FROM {TABLE} d WHERE d.kind=r.kind AND d.id=r.id)", [kind]
        if archived is not None:
            where += " AND r.archived=?"
            args.append(int(archived))
        with self.service.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM records r WHERE " + where, args).fetchone()[0]
            rows = db.execute("SELECT r.id,r.kind,r.created_at,r.archived,r.summary,r.summary_sha256 FROM records r WHERE " + where +
                              " ORDER BY r.created_at DESC,r.id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
            items = [dict(self.service._decode(row), deleted=False, deleted_at=None) for row in rows]
        return {"items": items, "total": total, "offset": offset, "limit": limit}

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


class ExecutionFacade(_Facade):
    def __init__(self, lifecycle, service, kind):
        super().__init__(lifecycle, service)
        self.kind, self.table = kind, KINDS[kind]

    def get(self, identifier):
        return self.lifecycle.decorate(self.kind, self.service.get(identifier))

    def list(self, *, plan_id=None, offset=0, limit=50):
        with self.lifecycle.lock:
            return self._list(plan_id=plan_id, offset=offset, limit=limit)

    def _list(self, *, plan_id=None, offset=0, limit=50):
        self.lifecycle.plans._page(offset, limit, 100)
        where, args = f"NOT EXISTS(SELECT 1 FROM {TABLE} d WHERE d.kind=? AND d.id=e.id)", [self.kind]
        if plan_id is not None:
            where += " AND " + ("e.plan_id" if self.kind == "protocol_execution" else "json_extract(e.document,'$.plan_id')") + "=?"
            args.append(plan_id)
        with self.service.store.lock:
            total = self.service.store.db.execute(f"SELECT COUNT(*) FROM {self.table} e WHERE " + where, args).fetchone()[0]
            rows = self.service.store.db.execute(f"SELECT e.id FROM {self.table} e WHERE " + where +
                    " ORDER BY e.created_at DESC,e.id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        items = [self.get(row[0]) for row in rows]
        if self.kind != "protocol_execution":
            for item in items:
                item.pop("streams")
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def options(self, *args, **kwargs):
        value = self.service.options(*args, **kwargs)
        if self.kind == "protocol_execution":
            plan_id = kwargs.get("plan_id", args[0] if args else None)
            value["executions"] = self.list(plan_id=plan_id)["items"] if plan_id else []
        return value

    def preview(self, payload):
        with self.lifecycle.lock:
            self.lifecycle.assert_available("plan", payload["plan_id"])
        result = self.service.preview(payload)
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

    def create(self, payload, key=None):
        # Idempotent reads do not probe a runtime again. Creation probes run
        # outside control locks, then commit against the current lifecycle.
        with self.lifecycle.mutation(self.service):
            self.lifecycle.assert_available("plan", payload["plan_id"])
            if self._create_key(key):
                return self.lifecycle.decorate(self.kind, self.service.create(payload, key))
        prepared = self.service._build(payload)
        with self.lifecycle.mutation(self.service):
            self.lifecycle.assert_available("plan", payload["plan_id"])
            if self.service.plans.get(payload["plan_id"])["archived"]:
                raise HTTPException(409, "预检期间方案已归档，不能创建执行绑定")
            self._create_key(key)
            if self.kind == "protocol_execution":
                # An identical LIBERO binding must not revive a tombstone.
                with self.service.store.lock:
                    prior = self.service.store.db.execute(
                        f"SELECT e.id FROM {self.table} e JOIN {TABLE} d ON d.id=e.id AND d.kind=? WHERE e.identity_sha256=?",
                        (self.kind, digest(prepared))).fetchone()
                if prior:
                    raise HTTPException(409, "相同配置任务已删除，请复制方案后创建新任务")
            return self.lifecycle.decorate(self.kind, self.service.create(payload, key, _prepared=prepared))

    def _mutate(self, method, identifier, *args, **kwargs):
        self.lifecycle.assert_available(self.kind, identifier)
        loaded = self.service._load(identifier)
        value = loaded[0] if self.kind == "protocol_execution" else loaded
        self.lifecycle.assert_available("plan", value["plan_id"])
        # Cancel and repeated execute are control operations, not native probes.
        preflight = method != "cancel" and not (
            method == "execute" and self.kind == "protocol_execution" and loaded[1])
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
                result = getattr(self.service, method)(identifier, *args, **kwargs)
                if method == "cancel":
                    self.lifecycle.cancel_preflights(self.kind, identifier)
                return self.lifecycle.decorate(self.kind, result)

    def execute(self, identifier, *, _preflight=None):
        return self._mutate("execute", identifier, _preflight=_preflight)

    def resume(self, identifier, *, _preflight=None):
        return self._mutate("resume", identifier, _preflight=_preflight)

    def enqueue(self, identifier, stream_id, budget, *, resume=False, _preflight=None):
        return self._mutate("enqueue", identifier, stream_id, budget, resume=resume, _preflight=_preflight)

    def enqueue_pending(self, identifier, budget, *, _preflight=None):
        return self._mutate("enqueue_pending", identifier, budget, _preflight=_preflight)

    def cancel(self, identifier, *args):
        return self._mutate("cancel", identifier, *args)


class _ComposedFacade(_Facade):
    def __getattr__(self, name):
        method = getattr(self.service, name)
        if name not in {"preview", "create", "copy", "archive", "create_run", "execute", "resume", "cancel"}:
            return method
        def guarded(*args, **kwargs):
            if name in {"create_run", "execute", "resume", "cancel"}:
                # The service fences short commits. Native preflight happens
                # outside both composition and lifecycle locks.
                return method(*args, **kwargs)
            if name in {"preview", "create", "copy"}:
                with self.lifecycle.lock:
                    selections = args[0].get("members", []) if name != "copy" else args[1].get("members")
                    identifiers = ([member["plan_id"] for member in selections] if selections is not None else
                                   [member["source"]["plan_id"] for member in self.service.get(args[0])["members"]])
                    for identifier in identifiers:
                        self.lifecycle.assert_available("plan", identifier)
                result = method(*args, **kwargs)
                # Create/copy check deletion atomically at definition commit.
                # Preview has no commit, but a late response must still reject
                # sources removed during the native probe.
                if name == "preview":
                    with self.lifecycle.lock:
                        for identifier in identifiers:
                            self.lifecycle.assert_available("plan", identifier)
                return result
            with self.lifecycle.lock:
                if name == "archive" and (args[1] if len(args) > 1 else kwargs.get("archived", True)) is False:
                    definition = self.service.get(args[0])
                    identifiers = [member["source"]["plan_id"] for member in definition["members"]]
                    for identifier in identifiers:
                        self.lifecycle.assert_available("plan", identifier)
                return method(*args, **kwargs)
        return guarded


def bind_evaluation_lifecycle(manager, plans, protocol, robotwin, robocasa, robodojo=None, maniskill=None, simpler=None,
                              robotwin_serial=None, robocasa_serial=None, libero=None):
    services = (protocol, robotwin, robocasa) if robodojo is None else (protocol, robotwin, robocasa, robodojo)
    if maniskill is not None:
        services = (protocol, robotwin, robocasa, robodojo, maniskill)
    if simpler is not None:
        services = (protocol, robotwin, robocasa, robodojo, maniskill, simpler)
    if robotwin_serial is not None:
        services = (protocol, robotwin, robocasa, robodojo, maniskill, simpler, robotwin_serial)
    if robocasa_serial is not None:
        services = (protocol, robotwin, robocasa, robodojo, maniskill, simpler, robotwin_serial, robocasa_serial)
    if libero is not None:
        services = (protocol, robotwin, robocasa, robodojo, maniskill, simpler, robotwin_serial, robocasa_serial, libero)
    originals = dict(zip(KINDS, services))
    lifecycle = EvaluationLifecycle(manager, plans, {kind: service for kind, service in originals.items() if service is not None})
    facade = PlanFacade(lifecycle, plans)
    wrapped = []
    for kind, service in originals.items():
        if service is not None:
            service.plans = facade
            service = ExecutionFacade(lifecycle, service, kind)
        wrapped.append(service)
    return lifecycle, facade, *wrapped


def mount_evaluation_lifecycle_api(app, lifecycle):
    router = APIRouter(tags=["evaluation-lifecycle"])
    def endpoint(kind):
        def delete(identifier: str):
            return lifecycle.delete(kind, identifier)
        return delete
    for path, kind in (("protocol-plans", "plan"), ("protocol-task-sets", "task_set"),
                       ("protocol-executions", "protocol_execution"), ("robotwin-executions", "robotwin_execution"),
                       ("robocasa-executions", "robocasa_execution"), ("robodojo-executions", "robodojo_execution"),
                       ("maniskill-executions", "maniskill_execution"), ("simpler-executions", "simpler_execution"),
                       ("robotwin-serial-executions", "robotwin_serial_execution"),
                       ("robocasa-serial-executions", "robocasa_serial_execution"),
                       ("libero-executions", "libero_execution")):
        router.add_api_route("/api/" + path + "/{identifier}", endpoint(kind), methods=["DELETE"])
    app.include_router(router)
