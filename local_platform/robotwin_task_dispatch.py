"""Atomically queue a RoboTwin task's unfinished frozen configurations.

This is a control-plane operation. It does not change native evaluation,
qualification identities, stream denominators, or cumulative budget consumption.
"""
import json
import sqlite3
import uuid

from fastapi import APIRouter, HTTPException

from .evaluation_protocols import digest
from .model_control import now
from .protocol_plans.api import BoundedRoute
from .robotwin_execution.models import RunBudget
from .robotwin_execution.service import SOURCE, TERMINAL, encode, read_file


class RoboTwinTaskDispatch:
    def __init__(self, lifecycle, service):
        self.lifecycle, self.facade = lifecycle, service
        self.service = lifecycle.services["robotwin_execution"]
        self.manager, self.store = self.service.manager, self.service.store

    def _skip_reason(self, stream_id, state):
        with self.store.lock:
            history = self.store.db.execute("SELECT run_id,status FROM robotwin_stream_runs WHERE stream_id=?", (stream_id,)).fetchall()
        if any(row["status"] not in TERMINAL for row in history):
            return "active"
        owners = [getattr(self.manager, key, {}) for key in
                  ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup")]
        if any(any(row["run_id"] in owner for owner in owners) for row in history):
            return "cleanup"
        return None

    def _budget(self, value, stream, latest, requested):
        budget = dict(requested)
        old = RunBudget.model_validate(json.loads(latest["request"])).model_dump() if latest else None
        with self.store.lock:
            table = self.store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='robotwin_configuration_budgets'").fetchone()
            row = self.store.db.execute("SELECT binding FROM robotwin_configuration_budgets WHERE stream_id=?", (stream["stream_id"],)).fetchone() if table else None
        durable = json.loads(row[0]) if row else None
        if durable:
            if (durable["plan_sha256"] != value["plan_sha256"] or durable["requested_slots"] != stream["requested_slots"]
                    or old is not None and durable["candidate_wall_seconds"] != old["candidate_wall_seconds"]):
                raise ValueError("持久预算与冻结计划或单候选时限不一致")
            saved = RunBudget.model_validate({"candidate_budget": durable["max_candidates"],
                "wall_seconds": durable["max_wall_seconds"], "candidate_wall_seconds": durable["candidate_wall_seconds"]}).model_dump()
            if old:
                saved["candidate_budget"] = max(saved["candidate_budget"], old["candidate_budget"])
                saved["wall_seconds"] = max(saved["wall_seconds"], old["wall_seconds"])
            old = saved
        if old:
            budget["candidate_budget"] = max(budget["candidate_budget"], old["candidate_budget"])
            budget["wall_seconds"] = max(budget["wall_seconds"], old["wall_seconds"])
            budget["candidate_wall_seconds"] = old["candidate_wall_seconds"]
        return budget, bool(latest or durable)

    @staticmethod
    def _run(value, stream, budget, resume):
        return {"id": uuid.uuid4().hex[:16], "status": "queued", "created_at": now(), "source_kind": SOURCE,
            "robotwin_execution_id": value["id"], "robotwin_stream_id": stream["stream_id"], "benchmark_id": "robotwin",
            "backend_id": "sapien", "task_id": stream["task_id"], "model_id": value["model_id"],
            "purpose": "model_evaluation", "policy_id": "registered", "episodes": stream["requested_slots"],
            "seed": 100000 * (1 + stream["eval_seed"]), "max_steps": stream["max_steps"],
            "max_wall_seconds": min(budget["wall_seconds"], 7200), "capture_mode": "video" if value["capture"] else "none",
            "execution_binding": {"robotwin_definition_sha256": digest(value), "runtime_sha256": stream["runtime_sha256"],
                                  "model_sha256": value["model_binding"]["identity_sha256"]},
            "_robotwin_budget": budget, "_robotwin_resume": resume}

    def execute(self, identifier, payload):
        with self.lifecycle.preflight("robotwin_execution", identifier) as cancelled:
            return self._execute(identifier, payload, cancelled)

    def _execute(self, identifier, payload, cancelled):
        requested = RunBudget.model_validate(payload).model_dump()
        self.lifecycle.assert_available("robotwin_execution", identifier)
        value = self.service._load(identifier)
        self.lifecycle.assert_available("plan", value["plan_id"])
        if self.manager.stop.is_set():
            raise HTTPException(409, "平台正在停止，不能启动评测任务")
        # Native probes and asset checks must not own the global mutation or
        # process lock: another execution may need cancellation while they run.
        try:
            self.service._verify(value)
        except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(409, "任务预检失败，本次未新增入队：" + str(exc)) from exc
        with self.lifecycle.mutation(self.service):
            if cancelled.is_set():
                raise HTTPException(409, "预检期间已取消评测，本次不再派发")
            self.lifecycle.assert_available("robotwin_execution", identifier)
            if self.service._load(identifier) != value:
                raise HTTPException(409, "预检期间冻结执行身份改变，请重新检查")
            self.lifecycle.assert_available("plan", value["plan_id"])
            if self.service.plans.get(value["plan_id"])["archived"]:
                raise HTTPException(409, "预检期间方案已归档，不能启动评测任务")
            if self.manager.stop.is_set():
                raise HTTPException(409, "平台正在停止，不能启动评测任务")
            try:
                self.service._bind_streams(value)
                runs, skipped = [], []
                for stream in value["streams"]:
                    stream_id = stream["stream_id"]
                    state = self.service.ledger.state(stream_id)
                    reason = self._skip_reason(stream_id, state)
                    if (reason is None and state["next_slot"] >= stream["requested_slots"]
                            and state.get("halt_reason") != "cleanup_error"):
                        reason = "complete"
                    if reason is not None:
                        skipped.append({"stream_id": stream_id, "reason": reason})
                        continue
                    if state.get("halt_reason") in {"zero_action_limit", "seed_exhausted"}:
                        raise HTTPException(409, f"配置 {stream['configuration_id']} 已触发永久中止条件 {state['halt_reason']}，本次未新增入队")
                    runtime = read_file(stream["runtime_reference"]["path"], expected=stream["runtime_reference"]["sha256"])
                    if digest(runtime) != stream["runtime_sha256"]:
                        raise ValueError(f"配置 {stream['configuration_id']} 的原生运行身份摘要已变化")
                    latest = self.service._latest(stream_id)
                    self.service._stopped(latest)
                    budget, resume = self._budget(value, stream, latest, requested)
                    progressed = (state["next_slot"] > 0 or state["next_seed"] > 100000 * (1 + stream["eval_seed"])
                                  or state.get("active_seed") is not None or state["status"] in {"halted", "cancelled"})
                    runs.append(self._run(value, stream, budget, resume or progressed))
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
                raise HTTPException(409, "任务预检失败，本次未新增入队：" + str(exc)) from exc
            # No queue publication until every stream passes preflight and all
            # run/history/log rows commit. Dispatch cannot race this proc lock.
            try:
                with self.store.lock, self.store.db:
                    for run in runs:
                        self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)",
                            (run["id"], "queued", run["created_at"], encode(run)))
                        self.store.db.execute("INSERT INTO robotwin_stream_runs(run_id,execution_id,stream_id,created_at,request,status) VALUES(?,?,?,?,?,?)",
                            (run["id"], identifier, run["robotwin_stream_id"], run["created_at"], encode(run["_robotwin_budget"]), "queued"))
                        self.store.db.execute("INSERT INTO logs(run_id,time,level,message) VALUES(?,?,?,?)",
                            (run["id"], run["created_at"], "info", "RoboTwin 任务配置进入串行队列；保留累计预算、失败及未执行位置。"))
            except sqlite3.Error as exc:
                raise HTTPException(409, "任务入队保存失败，本次未新增运行") from exc
            for run in runs:
                self.manager.queue.put(run["id"])
            return {**self.facade.get(identifier), "dispatch": {
                "queued_stream_ids": [run["robotwin_stream_id"] for run in runs],
                "skipped_stream_ids": [item["stream_id"] for item in skipped], "skipped": skipped}}


def mount_robotwin_task_dispatch_api(app, lifecycle, service):
    dispatcher = RoboTwinTaskDispatch(lifecycle, service)
    router = APIRouter(prefix="/api/robotwin-executions", tags=["robotwin-execution"], route_class=BoundedRoute)

    @router.post("/{execution_id}/execute")
    def execute(execution_id: str, spec: RunBudget):
        return dispatcher.execute(execution_id, spec.model_dump())

    app.include_router(router)
    return dispatcher
