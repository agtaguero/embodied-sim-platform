"""Read-only retired LIBERO bindings, case evidence and cancellation.

Historical rows remain intact until their separately authorized cleanup. Nothing
in this service admits a model, creates runs or resumes an old evaluator.
"""
from copy import deepcopy
import json
import threading

from fastapi import HTTPException

from local_platform.persistence.domain import local_schema
from ..evaluation_protocols import digest
from .history_contract import seed_binding, reference_scope, REFERENCE_PROFILE, BENCHMARK_PROFILE
from .capture import capture_mode

TERMINAL = {"succeeded", "failed", "cancelled"}


class ProtocolExecutionService:
    def __init__(self, manager, plans):
        self.manager, self.store, self.plans = manager, manager.store, plans
        self.lock = threading.RLock()
        self.directory = manager.directory / "protocol-executions"
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.store.lock, self.store.db:
            local_schema(self.store.db, """
                CREATE TABLE IF NOT EXISTS protocol_executions (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, model_id TEXT NOT NULL,
                    capture INTEGER NOT NULL, identity_sha256 TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL, started INTEGER NOT NULL DEFAULT 0,
                    CHECK(capture IN (0,1)));
                CREATE TABLE IF NOT EXISTS protocol_case_attempts (
                    execution_id TEXT NOT NULL REFERENCES protocol_executions(id),
                    case_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    run_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                    result TEXT, error TEXT, run_deleted INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(execution_id, case_id, ordinal));
                CREATE TRIGGER IF NOT EXISTS protocol_attempt_update AFTER UPDATE ON runs
                WHEN json_extract(NEW.payload,'$.source_kind')='protocol_cases'
                BEGIN
                    UPDATE protocol_case_attempts SET status=NEW.status,
                        started_at=json_extract(NEW.payload,'$.started_at'),
                        finished_at=json_extract(NEW.payload,'$.finished_at'),
                        result=json_extract(NEW.payload,'$.result'), error=json_extract(NEW.payload,'$.error')
                    WHERE run_id=NEW.id;
                END;
                CREATE TRIGGER IF NOT EXISTS protocol_attempt_delete AFTER DELETE ON runs
                WHEN json_extract(OLD.payload,'$.source_kind')='protocol_cases'
                BEGIN
                    UPDATE protocol_case_attempts SET run_deleted=1 WHERE run_id=OLD.id;
                END;
            """)
        from .history_controllers import initialize
        initialize(self)


    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM protocol_executions WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, "协议执行绑定不存在")
        value = json.loads(row["document"])
        if digest(value) != row["sha256"] or value.get("id") != identifier:
            raise HTTPException(409, "冻结执行绑定摘要已改变")
        return value, bool(row["started"])


    @staticmethod
    def _case_reasons(value, case):
        return value["admission"][case["configuration_id"]]["reasons"] + value.get("case_admission", {}).get(case["case_id"], [])


    @staticmethod
    def _comparison_scope(plan):
        if plan["protocol"]["id"] == BENCHMARK_PROFILE:
            return "benchmark_serial_saved_protocol_cases"
        return "reference_saved_protocol_cases" if plan["protocol"]["id"] == REFERENCE_PROFILE else "custom_saved_protocol_cases"


    @staticmethod
    def _brief(value):
        plan = value["plan"]
        reasons = list(dict.fromkeys(reason for case in plan["cases"] for reason in ProtocolExecutionService._case_reasons(value, case)))
        blocked = sum(bool(ProtocolExecutionService._case_reasons(value, case)) for case in plan["cases"])
        return {key: value[key] for key in ("plan_id", "plan_name", "model_id", "model_name", "capture", "source_kind")} | {
            **{key: value[key] for key in ("id", "created_at") if key in value},
            "protocol": deepcopy(plan["protocol"]), "plan_sha256": plan["sha256"],
            "case_set_sha256": plan["case_set_sha256"], "classification": plan["classification"],
            "reference_seed": value["request"].get("reference_seed"),
            "capture_mode": capture_mode(value),
            **reference_scope(plan["protocol"]["id"]),
            "denominators": {key: plan[key] for key in ("protocol_expected_cases", "reference_selected_cases",
                "requested_cases", "effective_case_denominator", "requested_base_tasks", "selected_configurations")},
            "requested_cases": plan["requested_cases"], "effective_case_denominator": plan["effective_case_denominator"],
            "runnable_cases": len(plan["cases"]) - blocked, "blocked_cases": blocked,
            "status": "BLOCKED" if blocked else "READY", "reasons": reasons,
            "retired": True, "execution_available": False, "can_execute": False, "official_benchmark_score": False,
            "official_score_available": False, "comparison_scope": ProtocolExecutionService._comparison_scope(plan),
            "execution_mode": "persistent_task_session" if plan["protocol"]["id"] == BENCHMARK_PROFILE else "local_serial_queue",
            "metadata_plan_preserved": True}


    def _attempts(self, identifier, *, results=True, case_ids=None):
        columns = "execution_id,case_id,ordinal,run_id,status,created_at,started_at,finished_at,error,run_deleted"
        if results and getattr(self.store.db, "dialect", None) == "postgresql":
            columns += """,json_build_object('execution_status',result::json->'execution_status',
                'success',result::json->'success','summary',result::json->'summary',
                'case_id',result::json->'case_id','plan_sha256',result::json->'plan_sha256',
                'episodes',json_build_array(json_build_object('outcome',result::json#>'{episodes,0,outcome}',
                'success',result::json#>'{episodes,0,success}','steps',result::json#>'{episodes,0,steps}',
                'termination',result::json#>'{episodes,0,termination}')))::text AS result"""
        elif results:
            # Full results survive run deletion in SQLite. List/detail pages use
            # compact metrics and provenance; renders are read via run reports.
            columns += ",json_object('execution_status',json_extract(result,'$.execution_status')," \
                "'success',json_extract(result,'$.success'),'summary',json_extract(result,'$.summary')," \
                "'case_id',json_extract(result,'$.case_id'),'plan_sha256',json_extract(result,'$.plan_sha256')," \
                "'episodes',json_array(json_object('outcome',json_extract(result,'$.episodes[0].outcome')," \
                "'success',json_extract(result,'$.episodes[0].success'),'steps',json_extract(result,'$.episodes[0].steps')," \
                "'termination',json_extract(result,'$.episodes[0].termination')))) AS result"
        where, parameters = "execution_id=?", [identifier]
        if case_ids is not None:
            if not case_ids:
                return {}
            where += " AND case_id IN (" + ",".join("?" for _ in case_ids) + ")"
            parameters.extend(case_ids)
        with self.store.lock:
            rows = self.store.db.execute(f"SELECT {columns} FROM protocol_case_attempts WHERE {where} ORDER BY ordinal", parameters).fetchall()
        result = {}
        for row in rows:
            item = dict(row)
            if results:
                item["result"] = json.loads(item["result"]) if item["result"] else None
                if item["result"] and item["result"]["execution_status"] is None:
                    item["result"] = None
            item["run_deleted"] = bool(item["run_deleted"])
            result.setdefault(item["case_id"], []).append(item)
        return result


    def get(self, identifier):
        value, started = self._load(identifier)
        result = self._brief(value)
        attempts = self._attempts(identifier, results=False)
        latest = [items[-1] for items in attempts.values()]
        counts = {status: sum(item["status"] == status for item in latest) for status in (*TERMINAL, "queued", "running")}
        # Read only the boolean success field; status/list responses never carry large result/media payloads.
        with self.store.lock:
            successes = self.store.db.execute("""SELECT COUNT(*) FROM protocol_case_attempts a WHERE execution_id=? AND status='succeeded'
                AND CAST(json_extract(result,'$.episodes[0].success') AS TEXT)='1' AND ordinal=(SELECT MAX(ordinal) FROM protocol_case_attempts b
                WHERE a.execution_id=b.execution_id AND a.case_id=b.case_id)""", (identifier,)).fetchone()[0]
        denominator = result["effective_case_denominator"]
        completed, finished = counts["succeeded"], sum(counts[key] for key in TERMINAL)
        if started:
            result["status"] = ("running" if counts["running"] else "queued" if counts["queued"] else
                "cancelled" if counts["cancelled"] else "failed" if counts["failed"] else
                "BLOCKED" if result["blocked_cases"] else "succeeded")
        result.update(started=started, counts=counts, results_complete=completed == denominator,
            progress={"completed_cases": completed, "finished_cases": finished, "successes": successes,
                "denominator": denominator, "coverage": completed / denominator,
                "success_rate": successes / denominator if completed == denominator else None},
            can_resume=False)
        if value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE and started:
            from .history_controllers import controller_summary
            tasks = controller_summary(self, identifier)
            result["task_sessions"] = tasks
            if tasks["active"]:
                result.update(status="running", can_resume=False, results_complete=False)
            elif tasks["errors"]:
                result.update(status="failed" if tasks["counts"]["failed"] else "cancelled",
                              can_resume=False, results_complete=False)
            else:
                result["results_complete"] = completed == denominator and tasks["complete"]
            if not result["results_complete"]:
                result["progress"]["success_rate"] = None
        return result


    def list(self, *, plan_id=None, offset=0, limit=50):
        self.plans._page(offset, limit, 100)
        where, args = (" WHERE plan_id=?", [plan_id]) if plan_id else ("", [])
        with self.store.lock:
            total = self.store.db.execute("SELECT COUNT(*) FROM protocol_executions" + where, args).fetchone()[0]
            rows = self.store.db.execute("SELECT id FROM protocol_executions" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        return {"items": [self.get(row["id"]) for row in rows], "total": total, "offset": offset, "limit": limit}


    def cases(self, identifier, *, offset=0, limit=100):
        self.plans._page(offset, limit, 200)
        value, _ = self._load(identifier)
        page = value["plan"]["cases"][offset:offset + limit]
        attempts = self._attempts(identifier, case_ids=[case["case_id"] for case in page])
        items = []
        for case in page:
            history = attempts.get(case["case_id"], [])
            latest = history[-1] if history else {}
            reasons = self._case_reasons(value, case)
            try:
                bound_seed = seed_binding(case, value["plan"]["protocol"]["id"], value["request"].get("reference_seed"))
            except ValueError:
                bound_seed = None
            items.append(dict(deepcopy(case), metadata_status=case["status"],
                execution_seed_binding=bound_seed,
                status=latest.get("status", "BLOCKED" if reasons else "READY"),
                blockers=[{"code": "execution_admission", "detail": reason} for reason in reasons],
                attempts=history, run_id=latest.get("run_id"), run_deleted=latest.get("run_deleted", False),
                result=latest.get("result"), error=latest.get("error")))
        return {"items": items, "total": len(value["plan"]["cases"]), "offset": offset, "limit": limit,
                "effective_case_denominator": value["plan"]["effective_case_denominator"]}


    def case(self, identifier, case_id):
        value, _ = self._load(identifier)
        index = next((index for index, case in enumerate(value["plan"]["cases"]) if case["case_id"] == case_id), None)
        if index is None:
            raise HTTPException(404, "冻结协议案例不存在")
        result = self.cases(identifier, offset=index, limit=1)["items"][0]
        with self.store.lock:
            latest = self.store.db.execute("SELECT result FROM protocol_case_attempts WHERE execution_id=? AND case_id=? ORDER BY ordinal DESC LIMIT 1",
                (identifier, case_id)).fetchone()
        result["result"] = json.loads(latest["result"]) if latest and latest["result"] else None
        result["run_artifacts_available"] = result["run_id"] is not None and not result["run_deleted"]
        return result


    def cancel(self, identifier):
        with self.lock:
            self._load(identifier)
            from .history_controllers import cancel_controllers
            cancel_controllers(self, identifier)
            for history in self._attempts(identifier, results=False).values():
                latest = history[-1]
                if latest["status"] not in TERMINAL:
                    self.manager.cancel(latest["run_id"])
            return self.get(identifier)
