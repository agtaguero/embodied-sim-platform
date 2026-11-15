"""Read historical composition ledgers without creating or dispatching work.

Frozen definitions/sources and child evidence remain exportable and checked.
Only archiving and cancellation can update the old ledger.
"""
from contextlib import contextmanager, nullcontext
import fcntl
import json
from pathlib import Path
import sqlite3
import threading
import uuid

from fastapi import HTTPException

from ..evaluation_protocols import digest
from local_platform.native.serde import now
from ..protocol_plans.service import encoded

SCHEMA = "composed-evaluation-plan.v1"
RUN_SCHEMA = "composed-evaluation-run.v1"
ERRORS = (HTTPException, OSError, ValueError, KeyError, TypeError, sqlite3.Error)


def error_text(exc):
    return str(getattr(exc, "detail", exc))[:2000]


class ComposedEvaluationService:
    def __init__(self, manager, plans, executions, robotwin=None, robocasa=None):
        self.manager, self.plans, self.executions = manager, plans, executions
        self.lifecycle = None
        from .robotwin_source import RoboTwinSource
        self.robotwin = RoboTwinSource(robotwin) if robotwin is not None else None
        from .robocasa_source import RoboCasaSource
        self.robocasa = RoboCasaSource(robocasa) if robocasa is not None else None
        self.directory = Path(manager.directory) / "composed-evaluations"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "compositions.sqlite3"
        self.lock = threading.RLock()
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sources (
                    plan_id TEXT NOT NULL REFERENCES plans(id), source_id TEXT NOT NULL,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(plan_id,source_id));
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL REFERENCES plans(id), created_at TEXT NOT NULL,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS plans_page ON plans(archived,created_at DESC,id DESC);
                CREATE INDEX IF NOT EXISTS runs_page ON runs(plan_id,created_at DESC,id DESC);
            """)

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def mutation(self):
        lifecycle = self.lifecycle.lock if self.lifecycle is not None else nullcontext()
        with lifecycle, self.lock, (self.directory / "control.lock").open("a+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    @staticmethod
    def _decode(row, expected_id=None):
        if row is None:
            raise HTTPException(404, "组合评测记录不存在")
        try:
            value = json.loads(row["document"])
            if digest(value) != row["sha256"] or (expected_id is not None and value["id"] != expected_id):
                raise ValueError("checksum differs")
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "组合评测冻结记录完整性校验失败") from exc
        return value

    def _load(self, identifier, *, run=False):
        table = "runs" if run else "plans"
        with self.connection() as db:
            row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
        value = self._decode(row, identifier)
        if value.get("schema") != (RUN_SCHEMA if run else SCHEMA):
            raise HTTPException(409, "组合评测记录版本无效")
        if not run:
            value["archived"] = bool(row["archived"])
        return value

    def _source(self, plan_id, source_id):
        with self.connection() as db:
            row = db.execute("SELECT document,sha256 FROM sources WHERE plan_id=? AND source_id=?", (plan_id, source_id)).fetchone()
        value = self._decode(row)
        if value.get("id") != source_id:
            raise HTTPException(409, "组合评测来源身份不一致")
        return value

    def _backend(self, selection):
        if selection.get("source_kind") == "robotwin_native":
            if self.robotwin is None:
                raise HTTPException(409, "RoboTwin 原生来源未接入")
            return self.robotwin
        if selection.get("source_kind") == "robocasa_native_stream":
            if self.robocasa is None:
                raise HTTPException(409, "RoboCasa 原生来源未接入")
            return self.robocasa
        return self.executions

    def get(self, identifier):
        # Historical reads do not inspect models, sources on disk, or runtimes.
        return self._load(identifier)

    def list(self, *, offset=0, limit=50, archived=None):
        self.plans._page(offset, limit, 100)
        where, args = (" WHERE archived=?", [int(archived)]) if archived is not None else ("", [])
        with self.connection() as db:
            total = db.execute("SELECT COUNT(*) FROM plans" + where, args).fetchone()[0]
            rows = db.execute("SELECT id FROM plans" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        return {"items": [self.get(row["id"]) for row in rows], "total": total, "offset": offset, "limit": limit}

    def archive(self, identifier, archived=True):
        if type(archived) is not bool:
            raise HTTPException(422, "archived must be boolean")
        with self.mutation():
            self.get(identifier)
            with self.connection(write=True) as db:
                db.execute("UPDATE plans SET archived=? WHERE id=?", (int(archived), identifier))
            return self.get(identifier)

    def check_export(self, identifier):
        for source_id in dict.fromkeys(member["source"]["plan_id"] for member in self.get(identifier)["members"]):
            self._source(identifier, source_id)

    def export(self, identifier):
        value = self.get(identifier)
        yield '{"definition":' + encoded(value) + ',"frozen_source_plans":['
        for index, source_id in enumerate(dict.fromkeys(member["source"]["plan_id"] for member in value["members"])):
            yield ("," if index else "") + encoded(self._source(identifier, source_id))
        yield "]}"

    def _save_run(self, run):
        run["updated_at"] = now()
        with self.connection(write=True) as db:
            db.execute("UPDATE runs SET document=?,sha256=? WHERE id=?", (encoded(run), digest(run), run["id"]))

    def get_run(self, identifier):
        run = self._load(identifier, run=True)
        blocked = False
        for member in run["members"]:
            member["execution"] = None
            if member["execution_id"]:
                try:
                    execution = self._backend(member["selection"]).get(member["execution_id"])
                    member["execution"] = execution
                    member.update(status=execution["status"], reasons=execution["reasons"],
                        runnable_cases=execution["runnable_cases"], blocked_cases=execution["blocked_cases"])
                except ERRORS as exc:
                    member.update(status="BLOCKED", error=error_text(exc))
            if member["error"]:
                member["reasons"] = list(dict.fromkeys(member["reasons"] + [member["error"]]))
            blocked |= bool(member["blocked_cases"] or member["error"] or not member["execution_id"])
        children = [member["execution"] for member in run["members"] if member["execution"]]
        states = [child["status"] for child in children]
        operation = run["operation"]
        pending = bool(operation and not operation["complete"])
        run.update(status=("cancelling" if pending and operation["kind"] == "cancel" else
            "dispatching" if pending else "running" if "running" in states else "queued" if "queued" in states else
            "cancelled" if run["cancel_requested"] else "failed" if "failed" in states else
            "BLOCKED" if blocked else "succeeded" if children and all(state == "succeeded" for state in states) else "READY"),
            retired=True, can_resume=False,
            results_complete=len(children) == len(run["members"]) and all(child["results_complete"] for child in children),
            member_count=len(run["members"]), blocked_members=sum(bool(member["blocked_cases"] or member["error"] or not member["execution_id"]) for member in run["members"]))
        return run

    def list_runs(self, *, plan_id=None, offset=0, limit=50):
        self.plans._page(offset, limit, 100)
        where, args = (" WHERE plan_id=?", [plan_id]) if plan_id else ("", [])
        with self.connection() as db:
            total = db.execute("SELECT COUNT(*) FROM runs" + where, args).fetchone()[0]
            rows = db.execute("SELECT id FROM runs" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        return {"items": [self.get_run(row["id"]) for row in rows], "total": total, "offset": offset, "limit": limit}

    def cancel(self, identifier):
        with self.mutation():
            run = self._load(identifier, run=True)
            op = run["operation"]
            if not op or op["kind"] != "cancel" or op["complete"]:
                op = {"id": uuid.uuid4().hex, "kind": "cancel", "complete": False}
                run["operation"] = op
            run["cancel_requested"] = True
            self._save_run(run)
            for member in run["members"]:
                if member["execution_id"]:
                    try:
                        self._backend(member["selection"]).cancel(member["execution_id"])
                    except ERRORS as exc:
                        member["error"] = error_text(exc)
                        self._save_run(run)
                        raise HTTPException(409, "成员取消中断，可重试取消：" + error_text(exc)) from exc
                member["dispatch"] = {"operation_id": op["id"], "action": "cancel", "complete": True}
                self._save_run(run)
            op["complete"] = True
            self._save_run(run)
            return self.get_run(identifier)
