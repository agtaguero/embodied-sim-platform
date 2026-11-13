"""Read-only comparisons of frozen execution bindings and their durable ledger.

No current catalog, model admission or runtime probe is consulted. One SQLite
read transaction supplies the ledger; native frozen file references are verified.
Model and weights are
comparison subjects; missing or different evaluation conditions suppress deltas.
"""
from __future__ import annotations

from copy import deepcopy
from contextlib import contextmanager
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import sqlite3
from urllib.parse import quote

from fastapi import HTTPException

from local_platform.evaluation_protocols import digest
from local_platform.evaluation_protocols.planning import MAX_CASES
from local_platform.integration.bindings import digest as integration_digest
from local_platform.protocol_execution.history_contract import PROFILE, REFERENCE_PROFILE, BENCHMARK_PROFILE, seed_binding


def _benchmark_controller_state(db, value):
    """Read durable task outcomes without importing models or probing runtimes."""
    from local_platform.protocol_execution.history_controllers import controller_rows
    rows = controller_rows(db, value["id"])
    expected = len({(case["configuration_id"], case["eval_seed"]) for case in value["plan"]["cases"]})
    complete = len(rows) == expected and all(row["status"] == "succeeded" for row in rows)
    status = ("running" if any(row["status"] == "running" for row in rows) else
              "queued" if any(row["status"] == "queued" for row in rows) else
              "failed" if any(row["status"] == "failed" for row in rows) else
              "cancelled" if any(row["status"] == "cancelled" for row in rows) else "succeeded" if complete else "BLOCKED")
    return complete, status


SCHEMA = "protocol-execution-comparison.v1"
DENOMINATORS = ("protocol_expected_cases", "reference_selected_cases", "requested_cases",
                "effective_case_denominator", "requested_base_tasks", "selected_configurations")
CASE_IDENTITY = ("protocol_sha256", "configuration_sha256", "configuration_id", "eval_seed",
                 "episode_index", "scenario", "policy_seed")
STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
EPISODE_FIELDS = ("case_id", "configuration_id", "task_id", "episode_index", "eval_seed", "seed",
    "policy_seed", "execution_seed_binding", "init_state_index", "initial_state_file_sha256",
    "task_definition_sha256", "reference_state_sha256", "warmup_control_steps",
    "warmup_simulation_time_seconds", "success_after_warmup", "success", "native_success",
    "outcome", "termination", "execution_status", "terminated", "truncated", "control_steps",
    "steps", "reward", "physics_steps", "simulation_time_seconds", "simulation_duration_seconds",
    "rpc_elapsed_ns", "prediction_compute_ns", "actual_forward_chunks", "error")
INTEGRATION_CONDITIONS = ("benchmark_id", "task_id", "robot_id", "control_mode", "controlled_arm",
    "input_profile", "output_profile", "source_control_frequency_hz", "timing_mode", "chunk_owner",
    "execution_horizon", "prediction_horizon", "uncommanded_actuators", "camera_fallback", "image_size",
    "target", "checkpoint_profile", "observation_mapping", "action_mapping", "environment_options")
PHYSICAL_INTEGRATION_CONDITIONS = tuple(field for field in INTEGRATION_CONDITIONS
    if field not in {"image_size", "checkpoint_profile", "observation_mapping", "action_mapping"}) + (
        "schema_version", "physical_target_id", "weights_attestation")
POLICY_CONDITIONS = ("id", "kind", "benchmark_id", "task_id", "suite", "backend_id", "episodes",
    "max_steps", "seed", "io_profile_id", "output_profile_id", "timing_mode", "control_frequency_hz",
    "warmup_steps", "warmup_action", "init_state_index", "initial_state_indices", "metric",
    "image_convention", "environment_options", "protocol_execution")
CONDITION_AXES = ("configuration.robot_id", "configuration.controller", "configuration.control_frequency_hz",
    "configuration.warmup_steps", "configuration.warmup_action", "configuration.max_steps", "configuration.max_time_seconds",
    "case.scenario", "seed_binding", "actual.reference_state_sha256", "actual.initial_full_state",
    "actual.execution_seed_binding", "actual.integration.input_profile", "actual.integration.output_profile",
    "actual.integration.execution_horizon", "actual.integration.prediction_horizon", "actual.integration.image_size",
    "actual.integration.observation_mapping", "actual.integration.action_mapping", "actual.reference_adaptations",
    "actual.integration.schema_version", "actual.integration.physical_target_id",
    "actual.candidate_seed", "actual.candidate_attempt", "configuration.groups.difficulty", "native_runtime",
    "actual.native_episode_seed", "actual.native_episode_id", "actual.layout_sha256", "actual.seed", "actual.instruction",
    "actual.initial_state_sha256")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _hash(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _check_digest(value, label):
    _require(isinstance(value, dict) and _hash(value.get("sha256")), label + " 缺少摘要")
    _require(value["sha256"] == digest({k: v for k, v in value.items() if k != "sha256"}),
             label + " 摘要不匹配")


def _pick(value, fields):
    return {key: deepcopy(value[key]) for key in fields if key in value}


_ENCODER = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _encoded(value):
    # Bound temporary serialization storage even for a complete exported report.
    for chunk in _ENCODER.iterencode(value):
        yield chunk.encode("utf-8")


def _stream_digest(value):
    result = hashlib.sha256()
    for chunk in _encoded(value):
        result.update(chunk)
    return result.hexdigest()


class _CaseConditions:
    """Hash the canonical case array and its enclosing conditions without storing it."""
    def __init__(self, metadata):
        self.array = hashlib.sha256(b"[")
        self.document = hashlib.sha256(b"{")
        self.metadata = metadata
        self.before = sorted(key for key in metadata if key < "cases")
        self.after = sorted(key for key in metadata if key > "cases")
        for key in self.before:
            self._field(key)
            self.document.update(b",")
        self.document.update(b'"cases":[')
        self.count = 0

    def _field(self, key):
        for chunk in _encoded(key):
            self.document.update(chunk)
        self.document.update(b":")
        for chunk in _encoded(self.metadata[key]):
            self.document.update(chunk)

    def add(self, conditions):
        if self.count:
            self.array.update(b",")
            self.document.update(b",")
        for chunk in _encoded(conditions):
            self.array.update(chunk)
            self.document.update(chunk)
        self.count += 1

    def finish(self):
        self.array.update(b"]")
        self.document.update(b"]")
        for key in self.after:
            self.document.update(b",")
            self._field(key)
        self.document.update(b"}")
        return self.array.hexdigest(), self.document.hexdigest()


class _AxisValues:
    """Keep a bounded preview and an ordered fingerprint of every distinct value."""
    def __init__(self):
        self.seen = set()
        self.preview = []
        self.sha = hashlib.sha256(b"[")

    def add(self, value):
        identity = digest(value)
        if identity in self.seen:
            return
        if self.seen:
            self.sha.update(b",")
        self.seen.add(identity)
        for chunk in _encoded(value):
            self.sha.update(chunk)
        if len(self.preview) < 20:
            self.preview.append(value)

    def finish(self):
        self.sha.update(b"]")
        return {"preview": self.preview, "total": len(self.seen), "sha256": self.sha.hexdigest(),
                "truncated": len(self.seen) > len(self.preview)}


class _CaseSinkError(Exception):
    """Keep consumer failures separate from source integrity validation errors."""


def _error(value):
    if value is None or isinstance(value, str):
        return value
    _require(isinstance(value, dict), "错误记录格式无效")
    return _pick(value, ("type", "detail"))


def _decode_binding(row):
    value = json.loads(row["document"])
    _require(isinstance(value, dict) and digest(value) == row["sha256"], "冻结执行绑定摘要不匹配")
    _require(value["schema_version"] == "protocol-execution-binding.v1"
             and value["source_kind"] == "protocol_cases", "不支持的冻结执行绑定")
    for field in ("id", "plan_id", "model_id", "created_at", "capture"):
        _require(value[field] == row[field], "冻结执行索引不匹配：" + field)
    _require(digest({k: v for k, v in value.items() if k not in {"id", "created_at"}})
             == row["identity_sha256"], "冻结执行身份摘要不匹配")
    _require(row["started"] in (0, 1) and type(value["capture"]) is bool, "冻结执行状态格式无效")
    plan, snapshot = value["plan"], value["protocol_snapshot"]
    _check_digest(plan, "冻结计划")
    _check_digest(snapshot, "冻结协议")
    _require(plan["schema_version"] == 1 and snapshot["schema_version"] == 1, "不支持的冻结计划版本")
    for field in ("id", "version", "sha256", "benchmark_id", "scope_basis"):
        _require(plan["protocol"][field] == snapshot[field], "冻结协议元数据不匹配：" + field)
    _require(value["request"]["plan_id"] == value["plan_id"]
             and value["request"]["model_id"] == value["model_id"]
             and value["request"]["capture"] == value["capture"], "冻结请求与绑定不匹配")
    _require(_hash(value["implementation_sha256"]) and _hash(value["planner_sha256"]), "缺少实现身份摘要")
    _require(plan["classification"] in {"complete", "official_subset", "custom"}, "计划分类无效")
    cases, configurations = plan["cases"], plan["configurations"]
    _require(isinstance(cases, list) and 0 < len(cases) <= MAX_CASES, "冻结案例集合为空或超过边界")
    _require(isinstance(configurations, list) and configurations, "冻结配置集合为空")
    configs = {item["id"]: item for item in configurations}
    _require(len(configs) == len(configurations), "冻结配置存在重复")
    for configuration in configurations:
        _check_digest(configuration, "冻结配置")
        _require(type(configuration["episodes"]) is int and 0 < configuration["episodes"] <= MAX_CASES
                 and isinstance(configuration["eval_seeds"], list) and 0 < len(configuration["eval_seeds"]) <= 100,
                 "冻结配置案例维度无效")
    _require(sum(c["episodes"] * len(c["eval_seeds"]) for c in configurations) <= MAX_CASES,
             "冻结配置案例集合超过边界")
    _require(all(type(plan[field]) is int and plan[field] > 0 for field in DENOMINATORS), "分母格式无效")
    _require(plan["requested_cases"] == plan["effective_case_denominator"] == len(cases), "冻结案例分母不匹配")
    _require(plan["selected_configurations"] == len(configs)
             and plan["requested_base_tasks"] == len({c["task_id"] for c in configurations}), "冻结任务范围不匹配")
    _require(plan["protocol_expected_cases"] == snapshot["expected_cases"], "冻结协议分母不匹配")
    _require(set(value["admission"]) == set(configs), "准入记录缺少配置或包含未知配置")
    case_ids, dimensions = [], set()
    for case in cases:
        config = configs[case["configuration_id"]]
        _require(case["protocol_sha256"] == snapshot["sha256"]
                 and case["configuration_sha256"] == config["sha256"]
                 and case["task_id"] == config["task_id"] and case["groups"] == config["groups"], "案例与冻结配置不匹配")
        _require(case["case_id"] == "case-" + digest({key: case[key] for key in CASE_IDENTITY}), "冻结案例身份不匹配")
        _require(type(case["episode_index"]) is int, "案例回合序号无效")
        dimension = (case["configuration_id"], case["eval_seed"], case["episode_index"])
        _require(dimension not in dimensions, "冻结案例维度重复")
        dimensions.add(dimension)
        case_ids.append(case["case_id"])
        scenario = case["scenario"]
        if scenario["kind"] == "saved_initial_states":
            _require(scenario["init_state_index"] == config["initial_state_indices"][case["episode_index"]]
                     and scenario["initial_state_file_sha256"] == config["initial_states"]["sha256"], "冻结初态与配置不匹配")
        _require(isinstance(case["blockers"], list), "案例阻塞原因格式无效")
    expected = {(c["id"], seed, index) for c in configurations for seed in c["eval_seeds"]
                for index in range(c["episodes"])}
    _require(dimensions == expected and len(case_ids) == len(set(case_ids)), "冻结案例集合不完整或重复")
    _require(plan["case_set_sha256"] == digest(case_ids), "冻结案例集合摘要不匹配")
    _require(set(value.get("case_admission", {})).issubset(case_ids), "准入记录包含未知案例")
    for item in value["admission"].values():
        _require(isinstance(item["reasons"], list) and all(isinstance(r, str) for r in item["reasons"]), "准入原因无效")
    for reasons in value.get("case_admission", {}).values():
        _require(isinstance(reasons, list) and all(isinstance(r, str) for r in reasons), "案例准入原因无效")
    runtime = value.get("runtime")
    if runtime is not None:
        _require(isinstance(runtime, dict), "冻结原生环境格式无效")
        identity = runtime.get("runtime_identity")
        if isinstance(identity, dict) and "sha256" in identity:
            _check_digest(identity, "冻结原生环境身份")
    fixed = value.get("fixed_model")
    if fixed is not None:
        _require(isinstance(fixed, dict) and fixed["model_id"] == value["model_id"], "冻结模型身份不匹配")
        _require(_hash(fixed["model_manifest_sha256"]) and _hash(fixed["weights_sha256"]), "冻结模型摘要无效")
    return value


def _planned_conditions(value, case, configuration):
    profile = value["plan"]["protocol"]["id"]
    issues = []
    try:
        bound_seed = seed_binding(case, profile, value["request"].get("reference_seed"))
    except (ValueError, KeyError, TypeError):
        bound_seed = None
        issues.append("缺少可解释的冻结种子或该协议的条件解析器")
    if case["scenario"].get("resolution") != "saved_state_reference":
        issues.append("冻结案例尚未解析实际初态")
    conditions = {"case": {key: deepcopy(case[key]) for key in (*CASE_IDENTITY, "case_id", "task_id", "groups")},
        "configuration": deepcopy(configuration), "seed_binding": bound_seed, "actual": None}
    return conditions, issues


def _result(value, case, configuration, raw, status, conditions):
    if raw is None:
        _require(status != "succeeded", "完成案例缺少结果")
        return None, []
    result = json.loads(raw)
    _require(isinstance(result, dict), "案例结果格式无效")
    issues = []
    _require(result.get("case_id") == case["case_id"], "结果案例身份不匹配")
    for field, expected in (("plan_sha256", value["plan"]["sha256"]),
            ("configuration_id", case["configuration_id"]), ("classification", value["plan"]["classification"]),
            ("frozen_case", case), ("frozen_configuration", configuration), ("frozen_protocol", value["plan"]["protocol"])):
        if field in result:
            _require(result[field] == expected, "结果与冻结绑定不匹配：" + field)
    runtime = (value.get("runtime") or {}).get("runtime_identity")
    if "runtime_identity" in result:
        _require(result["runtime_identity"] == runtime, "结果原生环境身份不匹配")
    if not isinstance(result.get("runtime_identity"), dict) or not _hash(result["runtime_identity"].get("sha256")):
        issues.append("结果缺少实际原生 runtime 身份证据")
    fixed = value.get("fixed_model") or {}
    provenance = result.get("provenance", {})
    for field, expected in {"model_id": value["model_id"], "model_manifest_sha256": fixed.get("model_manifest_sha256"),
            "weights_sha256": fixed.get("weights_sha256"), "plan_sha256": value["plan"]["sha256"],
            "protocol_sha256": case["protocol_sha256"], "configuration_sha256": case["configuration_sha256"],
            "case_set_sha256": value["plan"]["case_set_sha256"]}.items():
        if field in provenance:
            _require(provenance[field] == expected, "结果来源身份不匹配：" + field)
    episodes = result.get("episodes")
    _require(isinstance(episodes, list) and len(episodes) == 1 and isinstance(episodes[0], dict), "结果必须含一个完整案例回合")
    episode = episodes[0]
    _require(type(episode.get("success")) is bool and type(result.get("success")) is bool
             and episode["success"] == result["success"], "结果成功标记无效")
    if "native_success" in episode:
        _require(type(episode["native_success"]) is bool and (not episode["success"] or episode["native_success"]),
                 "成功标记与原生成功证据矛盾")
    completed = status == "succeeded"
    _require(result.get("execution_status") in {"completed", "failed"}, "结果执行状态无效")
    _require((result.get("execution_status") == "completed") == completed, "执行状态与账本不匹配")
    expected_outcome = "SUCCESS" if episode["success"] else "TASK_FAILURE" if completed else "EXECUTION_ERROR"
    _require(episode.get("outcome") == expected_outcome and (completed or not episode["success"]), "案例结果类型与状态不匹配")
    expected_fields = {"case_id": case["case_id"], "configuration_id": case["configuration_id"],
        "task_id": case["task_id"], "episode_index": case["episode_index"], "eval_seed": case["eval_seed"],
        "init_state_index": case["scenario"].get("init_state_index"),
        "initial_state_file_sha256": case["scenario"].get("initial_state_file_sha256"),
        "task_definition_sha256": configuration.get("task_definition", {}).get("sha256"),
        "warmup_control_steps": configuration.get("warmup_steps")}
    bound_seed = conditions["seed_binding"]
    if bound_seed:
        expected_fields.update(seed=bound_seed["policy_seed"], policy_seed=bound_seed["policy_seed"], execution_seed_binding=bound_seed)
    for field, expected in expected_fields.items():
        if field in episode:
            _require(episode[field] == expected, "实际案例条件与冻结绑定不匹配：" + field)
    actual = _pick(episode, ("init_state_index", "initial_state_file_sha256", "task_definition_sha256",
                           "reference_state_sha256", "execution_seed_binding", "warmup_control_steps",
                           "warmup_simulation_time_seconds"))
    actual["runtime_identity_sha256"] = (result.get("runtime_identity") or {}).get("sha256")
    # Preserve the policy/integration settings actually written by the worker.
    # Their model IDs and algorithm names are subjects, while observation/action
    # preprocessing and execution horizons are comparison conditions.
    integration, policy = result.get("integration_plan"), result.get("policy_protocol")
    if integration is not None:
        _require(isinstance(integration, dict) and integration.get("sha256") == integration_digest(
            {key: item for key, item in integration.items() if key != "sha256"}), "结果适配绑定摘要不匹配")
        for field, expected in (("model_id", value["model_id"]), ("task_id", case["task_id"]),
                ("robot_id", configuration.get("robot_id")), ("control_mode", configuration.get("controller"))):
            _require(integration.get(field) == expected, "结果适配条件与冻结案例不匹配：" + field)
        if "integration_plan_sha256" in provenance:
            _require(integration["sha256"] == provenance["integration_plan_sha256"], "结果适配来源摘要不匹配")
        conditions = (PHYSICAL_INTEGRATION_CONDITIONS if integration.get("schema_version") == "physical-policy-binding.v1"
                      else INTEGRATION_CONDITIONS)
        actual["integration"] = _pick(integration, (*conditions, "schema_version"))
        missing = [field for field in conditions if integration.get(field) is None]
        if missing:
            issues.append("结果缺少核心适配条件：" + ", ".join(missing))
    if policy is not None:
        _require(isinstance(policy, dict), "结果策略协议格式无效")
        for field, expected in (("task_id", case["task_id"]), ("max_steps", configuration.get("max_steps")),
                ("warmup_steps", configuration.get("warmup_steps")), ("warmup_action", configuration.get("warmup_action")),
                ("control_frequency_hz", configuration.get("control_frequency_hz")),
                ("init_state_index", case["scenario"].get("init_state_index"))):
            _require(policy.get(field) == expected, "实际策略协议与冻结条件不匹配：" + field)
        if bound_seed:
            _require(policy.get("seed") == bound_seed["policy_seed"]
                     and policy.get("protocol_execution", {}).get("seed_binding") == bound_seed, "实际策略种子绑定不匹配")
        if integration is not None:
            _require(policy.get("integration_plan_sha256") == integration["sha256"], "实际策略与适配身份不匹配")
        actual["policy"] = _pick(policy, POLICY_CONDITIONS)
    actual.update(_pick(result, ("reference_adaptations", "reference_pipeline_conformance")))
    for field in ("restored_full_state", "initial_full_state"):
        if field in episode:
            actual[field] = _pick(episode[field], ("sha256", "dtype", "shape"))
    required = ("init_state_index", "initial_state_file_sha256", "task_definition_sha256", "reference_state_sha256",
                "execution_seed_binding", "warmup_control_steps", "warmup_simulation_time_seconds", "integration", "policy")
    if any(field not in actual for field in required) or not _hash(actual.get("reference_state_sha256")):
        issues.append("结果缺少实际初态、种子、warmup 或策略适配条件证据")
    if completed:
        if "warmup_simulation_time_seconds" in actual:
            duration = actual["warmup_simulation_time_seconds"]
            expected_duration = configuration["warmup_steps"] / configuration["control_frequency_hz"]
            _require(type(duration) in (int, float) and math.isfinite(duration)
                     and math.isclose(duration, expected_duration, abs_tol=1e-6), "实际 warmup 时长不匹配")
            # The measured duration remains in the result. Compare the exact
            # frozen duration after validating numerical simulator precision.
            actual["warmup_simulation_time_seconds"] = expected_duration
    if value["plan"]["protocol"]["id"] == REFERENCE_PROFILE and any(
            not _hash(actual.get(field, {}).get("sha256")) for field in ("restored_full_state", "initial_full_state")):
        issues.append("reference 结果缺少完整初态摘要")
    compact_episode = _pick(episode, EPISODE_FIELDS)
    if "error" in compact_episode:
        compact_episode["error"] = _error(compact_episode["error"])
    compact = _pick(result, ("schema_version", "execution_status", "success", "case_id", "configuration_id",
        "plan_sha256", "classification", "elapsed_seconds", "reference_pipeline_conformance", "reference_adaptations"))
    compact.update(episodes=[compact_episode], actual_conditions=actual,
        evidence={"trace": _pick(episode.get("trace", {}), ("path", "sha256", "size_bytes", "rows")),
                  "result_schema": result.get("schema_version")},
        provenance=_pick(provenance, ("model_id", "model_manifest_sha256", "weights_sha256", "protocol_sha256",
            "configuration_sha256", "plan_sha256", "case_set_sha256", "integration_plan_sha256")))
    return compact, issues


class EvaluationComparisonService:
    def __init__(self, store, manager=None):
        self.store, self.manager = store, manager

    @staticmethod
    def _source_tables(db):
        from local_platform.evaluation.comparison.native import SOURCES
        candidates = {'protocol_executions': 'protocol_cases', 'robotwin_executions': 'robotwin_native',
                      'robocasa_executions': 'robocasa_native_stream',
                      **{namespace + '_executions': source for source, (namespace, _) in SOURCES.items()}}
        existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {table: source for table, source in candidates.items() if table in existing}

    def _active_runs(self):
        if self.manager is None:
            return set()
        with self.manager.proc_lock:
            return set().union(*(getattr(self.manager, name) for name in
                ('executing', 'processes', 'policy_processes', 'execution_leases', '_pending_execution_cleanup')))

    @staticmethod
    def _visible(db, table, kind):
        # Older standalone comparison stores have no lifecycle records.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evaluation_deletions'").fetchone():
            return "1=1"
        return (f"NOT EXISTS (SELECT 1 FROM evaluation_deletions d "
                f"WHERE d.kind='{kind}' AND d.id={table}.id)")

    @contextmanager
    def _snapshot(self, identifiers):
        # A separate read-only connection avoids committing or rolling back any
        # transaction owned by Store; BEGIN pins both selects to one WAL snapshot.
        with self.store.lock:
            path = next(row[2] for row in self.store.db.execute("PRAGMA database_list") if row[1] == "main")
        _require(bool(path), "比较需要持久化 Store 数据库")
        db = sqlite3.connect("file:" + quote(str(Path(path).resolve()), safe="/") + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN")
            placeholders = ",".join("?" for _ in identifiers)
            # This first read pins the snapshot before any binding or ledger is
            # decoded. Only IDs are materialized; large result bodies never are.
            tables = self._source_tables(db)
            found = set()
            for table in tables:
                found.update(row[0] for row in db.execute(
                    f"SELECT id FROM {table} WHERE id IN ({placeholders})", identifiers))
            if len(found) != len(identifiers):
                raise HTTPException(404, "协议执行绑定不存在")
            if identifiers and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evaluation_deletions'").fetchone():
                kinds = ','.join("'" + table.removesuffix('s') + "'" for table in tables)
                deleted = db.execute(f"SELECT id FROM evaluation_deletions WHERE kind IN ({kinds}) "
                    f"AND id IN ({placeholders}) LIMIT 1", identifiers).fetchone()
                if deleted:
                    raise HTTPException(409, "已删除的评测任务不可用于新的结果对比")
            yield db
        finally:
            db.close()

    def native_choices(self, *, plan_id=None, offset=0, limit=10):
        """Native historical choices without consulting current model readiness."""
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "分页范围无效")
        try:
            with self._snapshot([]) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='robotwin_executions'").fetchone():
                    return {"items": [], "total": 0, "offset": offset, "limit": limit}
                where, args = (" WHERE json_extract(document,'$.plan_id')=?", [plan_id]) if plan_id else ("", [])
                where += (" AND " if where else " WHERE ") + self._visible(db, "robotwin_executions", "robotwin_execution")
                total = db.execute("SELECT COUNT(*) FROM robotwin_executions" + where, args).fetchone()[0]
                rows = db.execute("SELECT * FROM robotwin_executions" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, offset))
                items = []
                for row in rows:
                    items.append(self._native_choice(row, db))
                return {"items": items, "total": total, "offset": offset, "limit": limit}
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            raise HTTPException(409, "双臂历史来源完整性校验失败：" + str(exc)) from exc

    def robocasa_choices(self, *, plan_id=None, offset=0, limit=10):
        """Historical ordered-stream choices, independent of live qualification."""
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "分页范围无效")
        try:
            with self._snapshot([]) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='robocasa_executions'").fetchone():
                    return {"items": [], "total": 0, "offset": offset, "limit": limit}
                where, args = (" WHERE json_extract(document,'$.plan_id')=?", [plan_id]) if plan_id else ("", [])
                where += (" AND " if where else " WHERE ") + self._visible(db, "robocasa_executions", "robocasa_execution")
                total = db.execute("SELECT COUNT(*) FROM robocasa_executions" + where, args).fetchone()[0]
                rows = db.execute("SELECT * FROM robocasa_executions" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, offset))
                items = []
                for row in rows:
                    items.append(self._robocasa_choice(row, db))
                return {"items": items, "total": total, "offset": offset, "limit": limit}
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            raise HTTPException(409, "RoboCasa 历史来源完整性校验失败：" + str(exc)) from exc

    @staticmethod
    def _native_choice(row, db):
        from local_platform.evaluation.comparison.robotwin import frozen
        value, plan, _, streams = frozen(row)
        scored = success = 0
        for stream in streams.values():
            result = db.execute("SELECT COUNT(*),COALESCE(SUM(success),0) FROM robotwin_admission_slots WHERE stream_id=?", (stream["stream_id"],)).fetchone()
            scored += result[0]
            success += result[1]
        size = plan["effective_case_denominator"]
        return {**_pick(value, ("id", "plan_id", "plan_name", "model_id", "model_name", "created_at", "capture", "classification")),
            "source_kind": "robotwin_native", "protocol": plan["protocol"], "status": "succeeded" if scored == size else "INCOMPLETE",
            "denominators": {key: plan[key] for key in DENOMINATORS}, "counts": {}, "reference_seed": None,
            "progress": {"completed_cases": scored, "finished_cases": scored, "successes": success,
                         "denominator": size, "coverage": scored / size, "success_rate": success / size if scored == size else None}}

    @staticmethod
    def _robocasa_choice(row, db):
        from local_platform.evaluation.comparison.robocasa import frozen, ledger_evidence
        value, plan, contract, _, streams, _ = frozen(row, db)
        histories, states, _ = ledger_evidence(value, contract, streams, db)
        scored = sum(state["cursor"] for state in states.values())
        success = sum(attempt["completed"] and attempt["success"] for history in histories.values()
                      for attempts in history.values() for attempt in attempts)
        size = plan["effective_case_denominator"]
        return {**_pick(value, ("id", "plan_id", "plan_name", "model_id", "model_name", "created_at", "capture", "classification")),
            "source_kind": "robocasa_native_stream", "protocol": plan["protocol"], "counts": {}, "reference_seed": None,
            "denominators": {key: plan[key] for key in DENOMINATORS}, "status": "succeeded" if scored == size else "INCOMPLETE",
            "progress": {"completed_cases": scored, "finished_cases": scored, "successes": success,
                         "denominator": size, "coverage": scored / size, "success_rate": success / size if scored == size else None}}

    @staticmethod
    def _protocol_choice(row, db):
        from local_platform.protocol_execution.service import ProtocolExecutionService
        value = _decode_binding(row)
        # _brief is a pure projection. Do not initialize the execution service:
        # its constructor creates directories, tables and triggers.
        brief = ProtocolExecutionService._brief(value)
        counts = dict.fromkeys(STATUSES, 0)
        successes = 0
        case_ids = {case["case_id"] for case in value["plan"]["cases"]}
        # Read compact fields only. Result/media bodies remain in SQLite, and
        # retries contribute only their latest durable attempt, as in get().
        for attempt in db.execute("""SELECT a.case_id,a.status,a.ordinal,
                json_extract(a.result,'$.episodes[0].success') AS success,
                json_type(a.result,'$.episodes[0].success') AS success_type
            FROM protocol_case_attempts a WHERE a.execution_id=? AND a.ordinal=(
                SELECT MAX(b.ordinal) FROM protocol_case_attempts b
                WHERE b.execution_id=a.execution_id AND b.case_id=a.case_id)""", (value["id"],)):
            _require(row["started"] and attempt["case_id"] in case_ids
                     and attempt["status"] in counts and attempt["ordinal"] > 0,
                     "冻结执行案例账本状态无效")
            if attempt["status"] == "succeeded":
                _require(attempt["success_type"] in {"true", "false"}, "完成案例缺少成功标记")
                successes += int(attempt["success"] == 1)
            counts[attempt["status"]] += 1
        status = brief["status"]
        if row["started"]:
            status = ("running" if counts["running"] else "queued" if counts["queued"] else
                "cancelled" if counts["cancelled"] else "failed" if counts["failed"] else
                "BLOCKED" if brief["blocked_cases"] else "succeeded")
        size = brief["effective_case_denominator"]
        completed = counts["succeeded"]
        controller_complete = True
        if value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE and row["started"]:
            controller_complete, status = _benchmark_controller_state(db, value)
        return {**_pick(brief, ("id", "plan_id", "plan_name", "model_id", "model_name", "created_at", "capture",
                    "classification", "protocol", "source_kind", "reference_seed", "denominators")),
            "status": status, "counts": counts,
            "progress": {"completed_cases": completed,
                "finished_cases": sum(counts[key] for key in ("succeeded", "failed", "cancelled")),
                "successes": successes, "denominator": size, "coverage": completed / size,
                "success_rate": successes / size if completed == size and controller_complete else None}}

    def current_choices(self, source, *, plan_id=None, offset=0, limit=10):
        from local_platform.evaluation.comparison.native import SOURCES, choice
        from local_platform.protocol_plans.service import ProtocolPlanService
        if source not in SOURCES:
            raise HTTPException(422, "未知原生评测来源")
        ProtocolPlanService._page(offset, limit, 100)
        namespace, _ = SOURCES[source]
        table, kind = namespace + '_executions', namespace + '_execution'
        try:
            with self._snapshot([]) as db:
                if table not in self._source_tables(db):
                    return {'items': [], 'total': 0, 'offset': offset, 'limit': limit}
                where, args = self._visible(db, table, kind), []
                if plan_id is not None:
                    where += " AND json_extract(document,'$.plan_id')=?"
                    args.append(plan_id)
                total = db.execute(f'SELECT COUNT(*) FROM {table} WHERE ' + where, args).fetchone()[0]
                rows = db.execute(f'SELECT * FROM {table} WHERE ' + where +
                                  ' ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?', (*args, limit, offset))
                active = self._active_runs()
                return {'items': [choice(row, db, source, active) for row in rows],
                        'total': total, 'offset': offset, 'limit': limit}
        except (ValueError, KeyError, TypeError, sqlite3.Error) as error:
            raise HTTPException(409, '原生评测来源完整性校验失败：' + str(error)) from error

    def execution_choice(self, identifier):
        """Resolve a frozen choice independently of pagination or live admission."""
        from local_platform.evaluation.comparison.native import SOURCES, choice
        legacy = {'protocol_cases': self._protocol_choice, 'robotwin_native': self._native_choice,
                  'robocasa_native_stream': self._robocasa_choice}
        try:
            with self._snapshot([identifier]) as db:
                for table, source in self._source_tables(db).items():
                    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
                    if row is not None:
                        return choice(row, db, source, self._active_runs()) if source in SOURCES else legacy[source](row, db)
        except (OSError, ValueError, KeyError, TypeError, IndexError, sqlite3.Error) as exc:
            raise HTTPException(409, "历史执行来源完整性校验失败：" + str(exc)) from exc

    @staticmethod
    def _execution(row, db, case_sink=None):
        value = _decode_binding(row)
        plan, issues = value["plan"], {}
        configs = {item["id"]: item for item in plan["configurations"]}
        case_ids = {case["case_id"] for case in plan["cases"]}
        for ledger_case in db.execute("SELECT DISTINCT case_id FROM protocol_case_attempts WHERE execution_id=?", (value["id"],)):
            _require(ledger_case[0] in case_ids, "账本包含冻结集合之外的案例")
            _require(row["started"], "未开始执行却存在案例账本")
        runtime = value.get("runtime") or {}
        identity = runtime.get("runtime_identity")
        if (not isinstance(identity, dict) or not _hash(identity.get("sha256"))
                or identity.get("schema_version") != "libero-protocol-execution-runtime.v1"
                or not identity.get("source_identity", {}).get("assets") or not identity.get("sources")
                or not _hash(identity.get("python_executable_sha256"))):
            issues["冻结记录缺少完整原生 runtime/资产身份"] = None
        scope = ("benchmark_serial_saved_protocol_cases" if plan["protocol"]["id"] == BENCHMARK_PROFILE else
                 "reference_saved_protocol_cases" if plan["protocol"]["id"] == REFERENCE_PROFILE else
                 "custom_saved_protocol_cases" if plan["protocol"]["id"] == PROFILE else "frozen_protocol_cases")
        conditions = {"protocol": plan["protocol"], "classification": plan["classification"], "comparison_scope": scope,
            "capture": value["capture"],
            "denominators": {key: plan[key] for key in DENOMINATORS}, "plan_sha256": plan["sha256"],
            "case_set_sha256": plan["case_set_sha256"], "planner_sha256": value["planner_sha256"],
            "runtime_identity_sha256": (identity or {}).get("sha256"),
            "runtime_binding_sha256": digest(_pick(runtime, ("runtime_identity", "python", "python_version", "versions", "source_path"))) if runtime else None,
            "implementation_sha256": value["implementation_sha256"], "reference_seed": value["request"].get("reference_seed")}
        condition_hashes = _CaseConditions(conditions)
        axes = {axis: _AxisValues() for axis in CONDITION_AXES}
        groups = {"suites": {}, "tasks": {}}
        cases, counts, successes, task_failures = [], dict.fromkeys((*STATUSES, "BLOCKED", "READY"), 0), 0, 0
        for case_index, case in enumerate(plan["cases"]):
            config = configs[case["configuration_id"]]
            reasons = value["admission"][case["configuration_id"]]["reasons"] + value.get("case_admission", {}).get(case["case_id"], [])
            case_conditions, case_issues = _planned_conditions(value, case, config)
            public_history = []
            latest_issues = []
            # The composite primary key (execution_id, case_id, ordinal) serves
            # this bounded read in ordinal order without sorting result bodies.
            history = db.execute("""SELECT a.*, r.id IS NOT NULL AS run_exists
                FROM protocol_case_attempts a LEFT JOIN runs r ON r.id=a.run_id
                WHERE a.execution_id=? AND a.case_id=? ORDER BY a.ordinal""", (value["id"], case["case_id"]))
            for attempt in history:
                attempt = dict(attempt)
                _require(not reasons, "阻塞案例不应含执行账本")
                _require(type(attempt["ordinal"]) is int and attempt["ordinal"] == len(public_history) + 1, "重试序号不连续")
                _require(attempt["status"] in STATUSES and attempt["run_deleted"] in (0, 1), "账本状态无效")
                _require(not public_history or public_history[-1]["status"] in {"failed", "cancelled"}, "已完成或在途案例出现非法重试")
                _require(bool(attempt["run_deleted"]) == (not bool(attempt["run_exists"])), "账本运行删除标记不一致")
                result, latest_issues = _result(value, case, config, attempt["result"], attempt["status"], case_conditions)
                public_history.append({**_pick(attempt, ("execution_id", "case_id", "ordinal", "run_id", "status",
                    "created_at", "started_at", "finished_at")), "run_deleted": bool(attempt["run_deleted"]),
                    "run_record_available": bool(attempt["run_exists"]), "error": _error(attempt["error"]), "result": result})
            case_issues.extend(latest_issues)
            latest = public_history[-1] if public_history else {}
            case_conditions["actual"] = latest["result"]["actual_conditions"] if latest.get("result") else None
            if not latest.get("result"):
                case_issues.append("尚无实际案例条件证据")
            status = latest.get("status", "BLOCKED" if reasons else "READY")
            counts[status] += 1
            if status == "succeeded":
                successes += int(latest["result"]["success"])
                task_failures += int(not latest["result"]["success"])
            issues.update(dict.fromkeys(case_issues))
            public_case = {**deepcopy(case), "metadata_status": case["status"], "status": status,
                "metadata_blockers": deepcopy(case["blockers"]),
                "blockers": [{"code": "execution_admission", "detail": reason} for reason in reasons],
                "conditions": case_conditions, "condition_issues": case_issues, "attempts": public_history,
                "result": latest.get("result"), "error": latest.get("error"), "run_id": latest.get("run_id"),
                "run_deleted": latest.get("run_deleted", False), "run_record_available": latest.get("run_record_available", False)}
            condition_hashes.add(case_conditions)
            for axis, accumulator in axes.items():
                axis_value = case_conditions
                for key in axis.split("."):
                    axis_value = axis_value.get(key) if isinstance(axis_value, dict) else None
                accumulator.add(axis_value)
            for name, group_id in (("suites", case["groups"].get("suite", "ungrouped")), ("tasks", case["task_id"])):
                group = groups[name].setdefault(group_id, {"counts": dict.fromkeys(counts, 0), "successes": 0})
                group["counts"][status] += 1
                group["successes"] += int(status == "succeeded" and latest["result"]["success"])
            if case_sink is None:
                cases.append(public_case)
            else:
                try:
                    case_sink(value["id"], case_index, public_case)
                except Exception as exc:
                    raise _CaseSinkError() from exc
        issues = list(issues)
        denominator = plan["effective_case_denominator"]
        complete = counts["succeeded"] == denominator
        if plan["protocol"]["id"] == BENCHMARK_PROFILE:
            controller_complete, _ = _benchmark_controller_state(db, value)
            complete = complete and controller_complete
            if not controller_complete:
                issues.append("基准任务会话尚未全部完成或清理失败，保留回合证据但不开放完整成绩比较")
        conditions["cases"], conditions_sha256 = condition_hashes.finish()
        fixed = value.get("fixed_model") or {}
        public = {**_pick(value, ("id", "created_at", "plan_id", "plan_name", "model_id", "model_name", "capture", "source_kind")),
            "binding_sha256": row["sha256"], "started": bool(row["started"]),
            **_pick(conditions, ("protocol", "classification", "comparison_scope", "denominators", "plan_sha256",
                "case_set_sha256", "planner_sha256", "implementation_sha256", "reference_seed")),
            "model_identity": {**_pick(fixed, ("model_id", "model_manifest_sha256", "weights_sha256", "protocol_sha256")),
                "algorithm": value["model"].get("algorithm"), "runtime_sha256": digest(fixed["runtime"]) if fixed.get("runtime") else None},
            "runtime_identity": {"sha256": conditions["runtime_identity_sha256"], "binding_sha256": conditions["runtime_binding_sha256"]},
            "conditions_sha256": conditions_sha256, "conditions_complete": not issues, "condition_issues": issues,
            "results_complete": complete, "counts": counts, "task_failures": task_failures,
            "progress": {"completed_cases": counts["succeeded"], "finished_cases": sum(counts[k] for k in ("succeeded", "failed", "cancelled")),
                "successes": successes, "denominator": denominator, "coverage": counts["succeeded"] / denominator,
                "success_rate": successes / denominator if complete else None},
            "official_benchmark_score": False, "official_score_available": False,
            **({"cases": cases} if case_sink is None else {"case_count": denominator})}
        public["group_summaries"] = {}
        for name, entries in groups.items():
            public["group_summaries"][name] = []
            for group_id, group in entries.items():
                group_counts, group_successes = group["counts"], group["successes"]
                size = sum(group_counts.values())
                public["group_summaries"][name].append({"id": group_id, "counts": group_counts,
                    "task_failures": group_counts["succeeded"] - group_successes,
                    "progress": {"denominator": size, "completed_cases": group_counts["succeeded"],
                        "finished_cases": sum(group_counts[k] for k in ("succeeded", "failed", "cancelled")),
                        "successes": group_successes, "coverage": group_counts["succeeded"] / size,
                        "success_rate": group_successes / size if group_counts["succeeded"] == size else None}})
        return public, conditions, {axis: accumulator.finish() for axis, accumulator in axes.items()}

    def compare(self, execution_ids, *, case_sink=None):
        """Compare one read snapshot; optionally deliver each case in plan order.

        ``case_sink(execution_id, zero_based_index, public_case)`` receives the
        complete case and attempt history while the snapshot is open. A sink
        must consume or persist it synchronously. Summary executions then expose
        ``case_count`` instead of ``cases``; consumer failures propagate after
        closing the source connection.
        """
        if (not isinstance(execution_ids, list) or not 2 <= len(execution_ids) <= 4
                or any(not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 240 for identifier in execution_ids)
                or len(set(execution_ids)) != len(execution_ids)):
            raise HTTPException(422, "请选择 2–4 个不同的冻结协议执行 ID")
        try:
            executions, conditions, axes = [], [], []
            with self._snapshot(execution_ids) as db:
                for identifier in execution_ids:
                    from local_platform.evaluation.comparison.native import SOURCES, execution as current_execution
                    for table, source in self._source_tables(db).items():
                        row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
                        if row is None:
                            continue
                        if source in SOURCES:
                            execution, condition, axis_values = current_execution(row, db, source, case_sink, self._active_runs())
                        elif source == 'protocol_cases':
                            execution, condition, axis_values = self._execution(row, db, case_sink)
                        else:
                            if source == 'robocasa_native_stream':
                                from local_platform.evaluation.comparison.robocasa import execution as historical_execution
                            else:
                                from local_platform.evaluation.comparison.robotwin import execution as historical_execution
                            execution, condition, axis_values = historical_execution(row, db, case_sink)
                        break
                    executions.append(execution)
                    conditions.append({**condition, "source_kind": execution["source_kind"]})
                    axes.append(axis_values)
            differences = []
            for field in sorted(set().union(*(item.keys() for item in conditions))):
                if any(item.get(field) != conditions[0].get(field) for item in conditions[1:]):
                    values = {identifier: item.get(field)
                              for identifier, item in zip(execution_ids, conditions)}
                    differences.append({"field": field, "values": values})
            if any(item["field"] == "cases" for item in differences):
                for axis in CONDITION_AXES:
                    values = {identifier: item[axis] for identifier, item in zip(execution_ids, axes)}
                    if any(value != values[execution_ids[0]] for value in values.values()):
                        differences.append({"field": "cases." + axis, "values": values})
            conditions_complete = all(item["conditions_complete"] for item in executions)
            same = not differences and conditions_complete
            scores = same and all(item["results_complete"] for item in executions)
            reasons = []
            if differences:
                reasons.append("冻结或实际执行条件不同，仅并列展示，不提供分差或胜负")
            if not conditions_complete:
                reasons.append("存在未解析或缺失的条件证据，不能认定为同条件")
            if not all(item["results_complete"] for item in executions):
                reasons.append("原始分母尚未全部完成，保留部分结果、阻塞、取消和执行异常")
            report = {"schema_version": SCHEMA, "execution_ids": list(execution_ids), "same_conditions": same,
                "conditions_complete": conditions_complete, "score_comparison_available": scores,
                "condition_issues": {item["id"]: item["condition_issues"] for item in executions},
                "official_benchmark_score": False, "official_score_available": False,
                "differences": differences, "reasons": reasons, "executions": executions,
                "pairwise": [{"left_execution_id": left["id"], "right_execution_id": right["id"],
                    "success_rate_difference": left["progress"]["success_rate"] - right["progress"]["success_rate"]}
                    for left, right in combinations(executions, 2)] if scores else []}
            report["sha256"] = _stream_digest(report)
            return report
        except _CaseSinkError as exc:
            raise exc.__cause__
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "冻结协议比较完整性校验失败：" + str(exc)) from exc
