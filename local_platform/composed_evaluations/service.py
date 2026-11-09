"""Local single-control-plane orchestration, with a durable cross-store ledger.

Definitions never change. Each run owns fresh copied protocol plans and bindings;
member scores retain their original denominators and are never added together.
An OS file lock serializes local mutations across threads/processes. It is not a
multi-node scheduler. External-store intents commit before each side effect.
"""
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import sqlite3
import threading
import uuid

from fastapi import HTTPException

from ..evaluation_protocols import digest
from ..model_control import now
from ..protocol_execution.models import ExecutionCreate
from ..protocol_plans.service import encoded
from ..vla.catalog import MODELS as VLA_MODELS
from .models import Copy, Create, Dispatch

SCHEMA = "composed-evaluation-plan.v1"
RUN_SCHEMA = "composed-evaluation-run.v1"
DENOMINATORS = ("protocol_expected_cases", "reference_selected_cases", "requested_cases",
                "effective_case_denominator", "requested_base_tasks", "selected_configurations")
MODEL_FIELDS = ("id", "algorithm", "model_kind", "manifest_sha256", "weights_sha256", "installation_sha256")
ERRORS = (HTTPException, OSError, ValueError, KeyError, TypeError, sqlite3.Error)


def error_text(exc):
    return str(getattr(exc, "detail", exc))[:2000]


def legacy_request_fingerprint(request):
    """Recognize old boolean-capture keys without rewriting their frozen rows."""
    legacy = deepcopy(request)
    for member in legacy.get("members") or []:
        if member.get("source_kind") in {"robotwin_native", "robocasa_native_stream"}:
            continue
        if member.get("capture_mode") == "video":
            return None  # Recording has no equivalent in the old request schema.
        member.pop("capture_mode", None)
    return digest(legacy)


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
                CREATE TABLE IF NOT EXISTS keys (
                    scope TEXT NOT NULL, key TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                    record_id TEXT NOT NULL, PRIMARY KEY(scope,key));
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

    @contextmanager
    def definition_mutation(self, source_ids):
        # Match the public facade's lock order while fencing plan deletion
        # only for the short definition commit, never for native previews.
        with self.mutation():
            if self.lifecycle is not None:
                for identifier in source_ids:
                    self.lifecycle.assert_available("plan", identifier)
            yield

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

    def _model(self, model):
        if self.robocasa is None and "robocasa-pandaomron-pi05.v1" in (model.get("execution_profile"), model.get("io_profile_id")):
            raise HTTPException(409, "RoboCasa 专属执行版本尚未接入组合来源")
        identity = {key: deepcopy(model.get(key)) for key in MODEL_FIELDS}
        verified = all(isinstance(identity[key], str) and len(identity[key]) == 64 and
                       all(character in "0123456789abcdef" for character in identity[key])
                       for key in ("manifest_sha256", "weights_sha256"))
        return dict(identity, name=model.get("name", model["id"]), status=model.get("status"),
                    family_name=model.get("family_name"), version=model.get("version"),
                    execution_profile=model.get("execution_profile"), io_profile_id=model.get("io_profile_id"),
                    readiness_scope=model.get("readiness_scope"), weights_attestation=model.get("weights_attestation"),
                    version_verified=verified, identity_sha256=digest(identity))

    @staticmethod
    def _policy():
        return {"aggregate_score": None, "official_score_available": False, "official_benchmark_score": False,
                "comparison_scope": "independent_member_protocols", "execution_mode": "local_serial_queue",
                "denominator_policy": "preserve_each_member_original_denominator"}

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

    def options(self, *, offset=0, limit=50):
        return {"models": [self._model(model) for model in self.manager.models.list()
                           if model.get("algorithm") in VLA_MODELS
                           and (self.robocasa is not None or "robocasa-pandaomron-pi05.v1" not in (model.get("execution_profile"), model.get("io_profile_id")))
                           and not {"robotwin-aloha-agilex-joint.v1", "robocasa-pandaomron-pi05.v1"}.intersection(
                               (model.get("execution_profile"), model.get("io_profile_id")))],
                "source_plans": self.plans.list(offset=offset, limit=limit, archived=False),
                "source_kinds": ["protocol_cases"],
                "defaults": {"capture": True}, "min_members": 2, "max_members": 32, **self._policy()}

    def _build(self, request):
        request = Create.model_validate(request).model_dump()
        sources, members = {}, []
        for index, selection in enumerate(request["members"]):
            identifier = selection["plan_id"]
            if identifier not in sources:
                # A missing/corrupt source cannot be represented as a frozen definition.
                sources[identifier] = self.plans.get(identifier, full=True)
            record = sources[identifier]
            plan = record["plan"]
            model, reasons = None, []
            try:
                model = self._model(self.manager.models.model(selection["model_id"]))
                if not model["version_verified"]:
                    raise HTTPException(409, "模型缺少完整已验证 manifest/weights 版本摘要")
                if ("robocasa-pandaomron-pi05.v1" in (model.get("execution_profile"), model.get("io_profile_id"))
                        and selection.get("source_kind") != "robocasa_native_stream"):
                    raise HTTPException(409, "RoboCasa 专属版本必须使用原生顺序流来源")
                qualification = self._backend(selection).preview(selection)
                reasons = qualification["reasons"]
            except ERRORS as exc:
                reasons = [error_text(exc)]
                qualification = {"runnable_cases": 0, "blocked_cases": plan["effective_case_denominator"]}
            members.append({"member_id": f"member-{index + 1:02d}", "selection": selection,
                "source": {"plan_id": identifier, "name": record["name"], "plan_sha256": plan["sha256"],
                    "case_set_sha256": plan["case_set_sha256"], "protocol": deepcopy(plan["protocol"]),
                    "benchmark_id": record["protocol_snapshot"].get("benchmark_id"),
                    "classification": plan["classification"], "denominators": {key: plan[key] for key in DENOMINATORS}},
                "model": model, "status": "BLOCKED" if reasons or qualification["blocked_cases"] else "READY",
                "reasons": reasons, "runnable_cases": qualification["runnable_cases"],
                "blocked_cases": qualification["blocked_cases"]})
        return {"schema": SCHEMA, "name": request["name"], "members": members,
                "status": "BLOCKED" if any(member["status"] == "BLOCKED" for member in members) else "READY",
                "readiness_scope": "snapshot_at_save", "source_plan_id": None, "copy_mode": None,
                **self._policy()}, sources

    def preview(self, request):
        return self._build(request)[0]

    def _replay(self, scope, key, fingerprint, *, legacy_fingerprint=None):
        self.plans._key(key)
        with self.connection() as db:
            row = db.execute("SELECT * FROM keys WHERE scope=? AND key=?", (scope, key)).fetchone() if key else None
        if row and row["request_sha256"] not in {fingerprint, legacy_fingerprint}:
            raise HTTPException(409, "同一幂等键不能用于不同的组合评测请求")
        return row["record_id"] if row else None

    @staticmethod
    def _save_key(db, scope, key, fingerprint, identifier):
        if key:
            db.execute("INSERT INTO keys VALUES(?,?,?,?)", (scope, key, fingerprint, identifier))

    def _insert(self, value, sources, scope, key, fingerprint):
        value = deepcopy(value)
        value.pop("archived", None)
        value.update(id="cep-" + uuid.uuid4().hex, created_at=now())
        with self.connection(write=True) as db:
            db.execute("INSERT INTO plans VALUES(?,?,0,?,?)", (value["id"], value["created_at"], encoded(value), digest(value)))
            for identifier, source in sources.items():
                db.execute("INSERT INTO sources VALUES(?,?,?,?)", (value["id"], identifier, encoded(source), digest(source)))
            self._save_key(db, scope, key, fingerprint, value["id"])
        return self.get(value["id"])

    def create(self, request, key=None):
        request = Create.model_validate(request).model_dump()
        fingerprint = digest(request)
        legacy = legacy_request_fingerprint(request)
        prior = self._replay("plan:create", key, fingerprint, legacy_fingerprint=legacy)
        if prior:
            return self.get(prior)
        # Runtime previews can hash large assets. They do not mutate the
        # composition store and must not delay cancellation of existing runs.
        value, sources = self._build(request)
        with self.definition_mutation(sources):
            prior = self._replay("plan:create", key, fingerprint, legacy_fingerprint=legacy)
            if prior:
                return self.get(prior)
            return self._insert(value, sources, "plan:create", key, fingerprint)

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

    def copy(self, identifier, request, key=None):
        request = Copy.model_validate(request).model_dump()
        scope, fingerprint = "plan:copy:" + identifier, digest(request)
        legacy = legacy_request_fingerprint(request)
        prior = self._replay(scope, key, fingerprint, legacy_fingerprint=legacy)
        if prior:
            return self.get(prior)
        original = self.get(identifier)
        if request["members"] is None:
            self._require_current_members(original)
        prepared = self._build(request) if request["members"] is not None else None
        source_ids = prepared[1] if prepared is not None else [member["source"]["plan_id"] for member in original["members"]]
        with self.definition_mutation(source_ids):
            prior = self._replay(scope, key, fingerprint, legacy_fingerprint=legacy)
            if prior:
                return self.get(prior)
            original = self.get(identifier)
            if request["members"] is None:
                value = original
                sources = {member["source"]["plan_id"]: self._source(identifier, member["source"]["plan_id"]) for member in original["members"]}
                value["name"] = request["name"]
                value["copy_mode"] = "preserve_frozen_versions"
            else:
                value, sources = prepared
                value["copy_mode"] = "reselect_versions"
            value["source_plan_id"] = identifier
            return self._insert(value, sources, scope, key, fingerprint)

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

    def _verify_member(self, definition, member):
        saved = member["source"]
        if self.lifecycle is not None:
            self.lifecycle.assert_available("plan", saved["plan_id"])
        frozen_source = self._source(definition["id"], saved["plan_id"])
        source = self.plans.get(saved["plan_id"], full=True)
        if (source["archived"] or source["plan"] != frozen_source["plan"] or
                source["provenance"] != frozen_source["provenance"] or
                source["binding"]["catalog_status"] != "current" or source["binding"]["planner_status"] != "current"):
            raise HTTPException(409, "来源计划已归档或固定协议/案例身份变化；请复制计划并重新选择")
        model = self._model(self.manager.models.model(member["selection"]["model_id"]))
        if not model["version_verified"] or member["model"] is None or model["identity_sha256"] != member["model"]["identity_sha256"]:
            raise HTTPException(409, "模型版本身份变化；请复制计划并明确重新选择版本")
        if model["status"] != "READY":
            raise HTTPException(409, "冻结模型当前不是 READY")

    @staticmethod
    def _require_current_members(definition):
        if any(row["selection"].get("source_kind") in {"robotwin_native", "robocasa_native_stream"} for row in definition["members"]):
            raise HTTPException(410, "旧 RoboTwin/RoboCasa v2 组合已退役；请在对应原生 v3 入口新建任务")

    def create_run(self, identifier, key=None):
        fingerprint = digest({"plan_id": identifier})
        with self.mutation():
            prior = self._replay("run:create", key, fingerprint)
            definition = self.get(identifier)
            self._require_current_members(definition)
            if self.lifecycle is not None:
                for member in definition["members"]:
                    self.lifecycle.assert_available("plan", member["source"]["plan_id"])
            if prior:
                run = self._load(prior, run=True)
                if run["creation_complete"]:
                    return self.get_run(prior)
            else:
                if definition["archived"]:
                    raise HTTPException(409, "归档组合计划不可创建新运行")
                run = {"schema": RUN_SCHEMA, "id": "cer-" + uuid.uuid4().hex, "plan_id": identifier,
                    "name": definition["name"], "created_at": now(), "creation_complete": False,
                    "started": False, "cancel_requested": False, "source_copies": {}, "operation": None,
                    "members": [dict(deepcopy(member), execution_id=None, copied_plan_id=None,
                        create_status="pending", error=None, dispatch=None) for member in definition["members"]], **self._policy()}
                with self.connection(write=True) as db:
                    db.execute("INSERT INTO runs VALUES(?,?,?,?,?)", (run["id"], identifier, run["created_at"], encoded(run), digest(run)))
                    self._save_key(db, "run:create", key, fingerprint, run["id"])
        self._finish_creation(run["id"], definition)
        return self.get_run(run["id"])

    def _finish_creation(self, identifier, definition, *, accepted_cancel=None):
        self._require_current_members(definition)
        for index in range(len(definition["members"])):
            with self.mutation():
                run = self._load(identifier, run=True)
                if run["cancel_requested"] and run["operation"] != accepted_cancel:
                    break
                member = run["members"][index]
                if member["create_status"] == "created":
                    continue
                try:
                    self._verify_member(definition, member)
                    if self.get(definition["id"])["archived"]:
                        raise HTTPException(409, "组合计划已归档，不能创建子执行")
                    source_id = member["source"]["plan_id"]
                    # Deterministic keys recover a crash between the two stores.
                    if source_id not in run["source_copies"]:
                        copied = self.plans.copy(source_id, "组合运行 " + identifier,
                                                 "composed-copy-" + digest([identifier, source_id]))
                        run["source_copies"][source_id] = copied["id"]
                        self._save_run(run)
                    member["copied_plan_id"] = run["source_copies"][source_id]
                    self._save_run(run)
                except ERRORS as exc:
                    self._creation_error(member, exc)
                    self._save_run(run)
                    continue
                selection = deepcopy(member)
            # Binding creation performs slow runtime probes. It owns an
            # idempotency key but neither of the composition's control locks.
            execution, failure = None, None
            try:
                execution = self._backend(selection["selection"]).create(
                    {**selection["selection"], "plan_id": selection["copied_plan_id"]},
                    "composed-binding-" + digest([identifier, selection["member_id"]]))
            except ERRORS as exc:
                failure = exc
            with self.mutation():
                run = self._load(identifier, run=True)
                member = run["members"][index]
                if member["create_status"] == "created":
                    continue  # Another creator committed the same keyed child.
                try:
                    if failure is not None:
                        raise failure
                    # Retain the binding identity even if cancellation or
                    # source changes happened while it was being created.
                    member["execution_id"] = execution["id"]
                    self._verify_member(definition, member)
                    self._verify_child(member)
                    if self.get(definition["id"])["archived"]:
                        raise HTTPException(409, "创建期间组合计划已归档")
                    member.update(create_status="created", error=None,
                        status=execution["status"], reasons=execution["reasons"],
                        runnable_cases=execution["runnable_cases"], blocked_cases=execution["blocked_cases"])
                except ERRORS as exc:
                    self._creation_error(member, exc)
                self._save_run(run)
        with self.mutation():
            run = self._load(identifier, run=True)
            run["creation_complete"] = all(member["create_status"] == "created" for member in run["members"])
            self._save_run(run)

    @staticmethod
    def _creation_error(member, exc):
        member.update(create_status="error", error=error_text(exc), status="BLOCKED", reasons=[error_text(exc)],
                      runnable_cases=0, blocked_cases=member["source"]["denominators"]["effective_case_denominator"])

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
        unstarted_runnable = any(member["execution"] and not member["execution"]["started"] and
                                 member["execution"]["runnable_cases"] > 0 and not member["error"]
                                 for member in run["members"])
        run.update(status=("cancelling" if pending and operation["kind"] == "cancel" else
            "dispatching" if pending else "running" if "running" in states else "queued" if "queued" in states else
            "cancelled" if run["cancel_requested"] else "failed" if "failed" in states else
            "BLOCKED" if blocked else "succeeded" if children and all(state == "succeeded" for state in states) else "READY"),
            can_resume=bool(not run["creation_complete"] or pending or any(child["can_resume"] for child in children) or
                            ((run["cancel_requested"] or run["started"]) and unstarted_runnable)),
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

    def _attempt_identity(self, execution_id):
        attempts = self.executions._attempts(execution_id, results=False)
        return digest({case_id: [(item["ordinal"], item["run_id"]) for item in history] for case_id, history in attempts.items()})

    def _verify_child(self, member):
        if member["selection"].get("source_kind") in {"robotwin_native", "robocasa_native_stream"}:
            return self._backend(member["selection"]).verify_child(member)
        value, _ = self.executions._load(member["execution_id"])
        fixed = value.get("fixed_model")
        try:
            actual_request = ExecutionCreate.model_validate(value["request"]).model_dump()
            expected_request = ExecutionCreate.model_validate(
                {**member["selection"], "plan_id": member["copied_plan_id"]}).model_dump()
        except (ValueError, TypeError) as exc:
            raise HTTPException(409, "子执行与组合冻结版本/案例身份不一致") from exc
        if (value["plan"]["sha256"] != member["source"]["plan_sha256"] or
                value["plan"]["case_set_sha256"] != member["source"]["case_set_sha256"] or
                actual_request != expected_request or
                (fixed is not None and (fixed.get("model_manifest_sha256") != member["model"]["manifest_sha256"] or
                 fixed.get("weights_sha256") != member["model"]["weights_sha256"]))):
            raise HTTPException(409, "子执行与组合冻结版本/案例身份不一致")
        return value

    def _preflight(self, run, definition, allow_partial, pending, cancelled):
        from ..evaluation_lifecycle import ExecutionPreflight
        self.check_export(definition["id"])
        eligible, problems, corrupt = [], [], []
        prepared = {}
        for member in run["members"]:
            try:
                self._verify_member(definition, member)
                if not member["execution_id"]:
                    raise HTTPException(409, member["error"] or "成员执行绑定尚未创建；请使用同一创建键恢复")
                try:
                    value = self._verify_child(member)
                except ERRORS:
                    corrupt.append(member["member_id"])
                    raise
                if self.lifecycle is not None:
                    kind = {"robotwin_native": "robotwin_execution", "robocasa_native_stream": "robocasa_execution"}.get(
                        member["selection"].get("source_kind"), "protocol_execution")
                    cancelled.append(pending.enter_context(self.lifecycle.preflight(kind, member["execution_id"])))
                verification = self._backend(member["selection"])._verify(value)
                prepared[member["member_id"]] = ExecutionPreflight(value, verification)
                child = self._backend(member["selection"]).get(member["execution_id"])
                member["error"] = None
                if child["blocked_cases"]:
                    problems.append(member["member_id"])
                if child["runnable_cases"]:
                    eligible.append(member["member_id"])
            except ERRORS as exc:
                member["error"] = error_text(exc)
                problems.append(member["member_id"])
        if corrupt:
            raise HTTPException(409, "成员冻结记录完整性校验失败，禁止执行：" + ", ".join(corrupt))
        if problems and not allow_partial:
            raise HTTPException(409, "组合含阻塞成员；原分母保留。仅显式 allow_partial=true 可执行可用部分：" + ", ".join(problems))
        if not eligible:
            raise HTTPException(409, "组合没有可执行成员；原分母保留")
        return eligible, prepared

    def _dispatch(self, identifier, kind, allow_partial):
        Dispatch.model_validate({"allow_partial": allow_partial})
        with ExitStack() as pending:
            return self._dispatch_staged(identifier, kind, allow_partial, pending)

    def _dispatch_staged(self, identifier, kind, allow_partial, pending):
        with self.mutation():
            run = self._load(identifier, run=True)
            definition = self.get(run["plan_id"])
            self._require_current_members(definition)
            if definition["archived"]:
                raise HTTPException(409, "归档组合计划不可启动或恢复")
            op = run["operation"]
            if run["cancel_requested"] and kind == "execute":
                return self.get_run(identifier)
            if kind == "execute" and run["started"] and (not op or op["complete"]):
                return self.get_run(identifier)
            if op and not op["complete"] and op["kind"] == "cancel":
                raise HTTPException(409, "取消尚未完成，请重试取消后恢复")
            if op and not op["complete"]:
                if op["allow_partial"] != allow_partial:
                    raise HTTPException(409, "未完成的分发须使用原 allow_partial 设置恢复")
            needs_creation = not run["creation_complete"]
        if needs_creation:
            self._finish_creation(identifier, definition, accepted_cancel=op if kind == "resume" else None)
        with self.mutation():
            run = self._load(identifier, run=True)
            if run["operation"] != op:
                raise HTTPException(409, "创建修复期间组合运行已改变或取消，本次不再派发")
            op = run["operation"]
            if self.get(run["plan_id"])["archived"]:
                raise HTTPException(409, "组合计划已归档，本次不再派发")
            before = digest(run)
        cancelled, failure = [], None
        try:
            eligible, prepared = self._preflight(run, definition, allow_partial, pending, cancelled)
        except ERRORS as exc:
            failure = exc
        with self.mutation():
            # A cancellation, resumed dispatch or creation repair wins over a
            # late preflight. Never overwrite the newer durable operation.
            if digest(self._load(identifier, run=True)) != before or any(event.is_set() for event in cancelled):
                raise HTTPException(409, "预检期间组合运行已改变或取消，本次不再派发")
            if self.get(run["plan_id"])["archived"]:
                raise HTTPException(409, "预检期间组合计划已归档，本次不再派发")
            self._save_run(run)
            if failure is not None:
                raise failure
            if not op or op["complete"]:
                op = {"id": uuid.uuid4().hex, "kind": kind, "allow_partial": allow_partial, "complete": False}
                run.update(operation=op, started=True, cancel_requested=False)
                for member in run["members"]:
                    member["dispatch"] = None
                self._save_run(run)
            for member in run["members"]:
                if member["member_id"] not in eligible:
                    continue
                self._verify_member(definition, member)
                intent = member["dispatch"]
                if intent and intent["operation_id"] == op["id"] and intent["complete"]:
                    continue
                if member["selection"].get("source_kind") in {"robotwin_native", "robocasa_native_stream"}:
                    try:
                        self._backend(member["selection"]).dispatch(
                            member, op, lambda: self._save_run(run), preflight=prepared[member["member_id"]])
                        member["error"] = None
                    except ERRORS as exc:
                        member["error"] = error_text(exc)
                        self._save_run(run)
                        raise HTTPException(409, "原生成员分发中断，已保存流进度：" + error_text(exc)) from exc
                    self._save_run(run)
                    continue
                execution_id = member["execution_id"]
                child = self.executions.get(execution_id)
                if intent is None:
                    action = "execute" if not child["started"] else "resume" if op["kind"] == "resume" and child["can_resume"] else None
                    intent = {"operation_id": op["id"], "action": action, "before_attempts": self._attempt_identity(execution_id), "complete": False}
                    member["dispatch"] = intent
                    self._save_run(run)
                try:
                    # A committed new attempt proves an interrupted side effect happened.
                    # Even if it already failed, replay must not create another attempt.
                    if intent["action"] and self._attempt_identity(execution_id) == intent["before_attempts"]:
                        getattr(self.executions, intent["action"])(execution_id, _preflight=prepared[member["member_id"]])
                    intent["complete"] = True
                    member["error"] = None
                except ERRORS as exc:
                    member["error"] = error_text(exc)
                    self._save_run(run)
                    raise HTTPException(409, "成员分发中断，已保存进度，可使用原设置恢复：" + error_text(exc)) from exc
                self._save_run(run)
            op["complete"] = True
            self._save_run(run)
            return self.get_run(identifier)

    def execute(self, identifier, *, allow_partial=False):
        return self._dispatch(identifier, "execute", allow_partial)

    def resume(self, identifier, *, allow_partial=False):
        return self._dispatch(identifier, "resume", allow_partial)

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
