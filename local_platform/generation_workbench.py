"""Read-only route discovery, outside every native worker identity boundary.

This projection never probes a runtime, refreshes a catalog, verifies weights,
or authorizes execution. All actions lead to existing preflight workflows.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from typing import Literal

from fastapi import HTTPException, Query

from .benchmark_catalog import ACTIVE_BENCHMARKS, manifest
from .model_profiles import native_execution_requirement
from .vla.catalog import MODELS
from .composed_tasks.contract import TEMPLATE_ID
from .resources.models import Reference
from .resources.service import content, digest, reference


ROOT = Path(__file__).resolve().parents[1]
ROUTES = ("expert", "model", "augmentation", "data")
ROUTE_LABELS = {"expert": "专家生成", "model": "真实模型采集", "augmentation": "示范扩增", "data": "已有数据导入与回放"}
METHOD_ROUTE = {"SCRIPT_PLANNER": "expert", "EXPERT_SCRIPT": "expert", "POLICY_ROLLOUT": "expert",
                "DEMO_AUGMENT": "augmentation", "SOURCE_REPLAY": "data"}
MAX_METADATA_ROWS = 10000
PREFLIGHT = "仅展示元数据；配置和执行前须由原入口重新核验输入、版本与本机条件。"


def operation(identifier, kind, label, *, status="unknown", reason="能力依据尚未核定；不等于官方未提供。",
              scope="benchmark", implementation_kind="unconfigured", method=None,
              entrypoint=None, local_execution="metadata_only", evidence=None,
              official_support="unknown", creates_new=False):
    return {"id": identifier, "kind": kind, "label": label, "status": status,
            "reason": reason, "scope": scope, "implementation_kind": implementation_kind,
            "method": method, "entrypoint": entrypoint, "local_execution": local_execution,
            "official_support": official_support, "evidence": evidence or [],
            "creates_new_demonstration": creates_new, "requires_preflight": True}


def task_row(benchmark, task, name=None, *, scope="benchmark", version=None):
    return {"id": f"{benchmark}:{task}" + (f":{version}" if version else ""),
            "benchmark_id": benchmark, "task_id": task, "task_name": name or task,
            "scope": scope, "task_version_id": version,
            "routes": [{"id": route, "label": ROUTE_LABELS[route], "operations": []} for route in ROUTES]}


def append(row, route, item):
    next(value for value in row["routes"] if value["id"] == route)["operations"].append(item)


def metadata_catalog():
    """Read only checked-in task declarations; retain the deferred denominator."""
    rows, benchmarks = [], []
    for benchmark in ACTIVE_BENCHMARKS:
        tasks = manifest(benchmark)["tasks"]
        rows.extend(task_row(benchmark, item["id"], item.get("name")) for item in tasks)
        benchmarks.append({"id": benchmark, "name": benchmark, "total_tasks": len(tasks), "deferred": False})
    path = ROOT / "config/evaluation-protocols/robodojo-simulation42.v1.json"
    protocol = json.loads(path.read_text())
    tasks = sorted({item["task_id"] for item in protocol["configurations"]})
    if len(tasks) != protocol["expected_base_tasks"]:
        raise ValueError("RoboDojo task denominator differs from its frozen protocol")
    rows.extend(task_row("robodojo", task) for task in tasks)
    benchmarks.append({"id": "robodojo", "name": "RoboDojo", "total_tasks": len(tasks), "deferred": False,
                       "generation_adapter_registered": False,
                       "protocol_configurations": protocol["expected_configurations"],
                       "protocol_cases": protocol["expected_cases"]})
    return rows, benchmarks


def scope_decisions(path=None):
    """A current project decision, not a permanent hardware/runtime restriction."""
    path = Path(path) if path is not None else ROOT / "config/generation-workbench/scope.json"
    if not path.exists():
        return []
    raw = path.read_bytes()
    if len(raw) > 64 * 1024:
        raise ValueError("Generation scope exceeds its metadata budget")
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"schema_version", "decisions"} or value["schema_version"] != "generation-workbench-scope.v1":
        raise ValueError("Invalid generation scope metadata")
    records = value["decisions"]
    if not isinstance(records, list) or len(records) > 32:
        raise ValueError("Invalid generation scope decisions")
    seen = set()
    for item in records:
        if not isinstance(item, dict) or set(item) != {"benchmark_id", "state", "decided_on", "reason"}:
            raise ValueError("Invalid generation scope decision fields")
        if any(not isinstance(item[key], str) or not 1 <= len(item[key]) <= 1000 for key in item):
            raise ValueError("Invalid generation scope decision values")
        if item["state"] not in {"active", "user_deferred"} or item["benchmark_id"] in seen:
            raise ValueError("Invalid or duplicate generation scope decision")
        seen.add(item["benchmark_id"])
    return deepcopy(records)


def peek_catalog(generation):
    """Do not call read()/catalog_snapshot(): those can launch a refresh process."""
    display = getattr(generation, "display", None)
    if display is None:
        return {"items": [], "catalog_status": {"state": "loading", "checked_at": None,
                "error": None, "refreshing": False, "cached": False, "stale": True}}
    with display._lock:
        return display._snapshot()


def resource_metadata(repo):
    """Inspect persisted documents/credentials, without _compile or asset reads."""
    with repo.lock:
        task_rows = repo.db.execute(
            "SELECT v.document FROM versions v JOIN resources r ON r.id=v.resource_id "
            "WHERE r.kind='task' ORDER BY v.resource_id,v.revision LIMIT ?", (MAX_METADATA_ROWS + 1,)).fetchall()
        instance_rows = repo.db.execute(
            "SELECT v.document,q.content_sha256,q.snapshot_sha256 FROM composed_task_instances q "
            "JOIN versions v ON v.id=q.version_id ORDER BY v.rowid LIMIT ?", (MAX_METADATA_ROWS + 1,)).fetchall()
    if max(len(task_rows), len(instance_rows)) > MAX_METADATA_ROWS:
        raise ValueError("Resource metadata exceeds the discovery row budget")
    tasks = {}
    for row in task_rows:
        item = json.loads(row[0])
        if item.get("content_sha256") != digest(content(item)):
            raise ValueError("Stored task document checksum differs")
        tasks[item["version_id"]] = {"task": reference(item), "name": item["name"],
                                      "template_id": item["data"].get("template_id"), "instances": []}
    invalid = 0
    for row in instance_rows:
        item = json.loads(row[0])
        try:
            ref = Reference.model_validate(item["data"]["task"]).model_dump(mode="json")
            snapshot = item["data"]["static_configuration"]["native_snapshot"]
            task = tasks.get(ref["version_id"])
            valid = (item["content_sha256"] == row[1] == digest(content(item))
                     and digest(snapshot) == row[2] and task is not None and task["task"] == ref
                     and task["template_id"] == TEMPLATE_ID
                     and item["data"]["static_configuration"].get("template_id") == TEMPLATE_ID)
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            invalid += 1
            continue
        task["instances"].append({"instance": reference(item), "name": item["name"], "snapshot_sha256": row[2]})
    return {"tasks": list(tasks.values()), "invalid_instance_credentials": invalid}


def recipe_operation(recipe, catalog_status):
    method = recipe.get("method")
    route = METHOD_ROUTE.get(method)
    if route is None:
        return None
    identifier, benchmark = recipe["id"], recipe["benchmark_id"]
    custom = (benchmark in {"portable", "custom"} or ".port." in identifier or ".port_replay." in identifier)
    legacy_augment = (method == "DEMO_AUGMENT" and
                      (benchmark == "portable" or recipe.get("sampling_preset") in
                       {"source_object_goal_xy", "source_object_xy", "source_object_reference_frames"}
                       or identifier == "robotwin.stack_blocks_two.clean.augment.v1"))
    scope = "legacy_custom" if legacy_augment or custom else "benchmark"
    kind = {"expert": "expert_generate", "augmentation": "augment", "data": "replay"}[route]
    implementation = ("expert_policy" if method == "POLICY_ROLLOUT" else
                      "legacy_custom_augmentation" if legacy_augment else
                      "source_replay" if method == "SOURCE_REPLAY" else
                      "recipe_augmentation" if method == "DEMO_AUGMENT" else "expert_script")
    reason = recipe.get("description") if recipe.get("available") else recipe.get("reason")
    reason = reason or "此配方等待本机条件和当前执行身份复核。"
    if catalog_status.get("stale") or catalog_status.get("error"):
        reason = "历史目录快照；" + reason
    if legacy_augment or custom:
        reason += " 自定义或历史派生能力，不作为官方扩增或跨引擎等价声明。"
    if method == "SOURCE_REPLAY":
        reason += " 重放已有源轨迹，不计为新增独立原始示范。"
    item = operation("recipe:" + identifier, kind, recipe.get("name") or identifier,
        status="available" if recipe.get("available") is True else "blocked", reason=reason,
        scope=scope, implementation_kind=implementation, method=method,
        entrypoint={"kind": "recipe", "recipe_id": identifier}, local_execution="exclusive",
        creates_new=method != "SOURCE_REPLAY")
    # source_kind=official describes an input pool, not method provenance.
    item.update(backend_id=recipe.get("backend_id"), robot_id=recipe.get("robot_id"),
                control_mode=recipe.get("control_mode"), validation_status=recipe.get("validation_status"),
                source_episode_count=recipe.get("source_episode_count"))
    return route, item


class GenerationWorkbench:
    def __init__(self, generation, resource_repo, models, source_registry, *, task_loader=metadata_catalog, scope_loader=scope_decisions):
        self.generation, self.resource_repo, self.models, self.source_registry = generation, resource_repo, models, source_registry
        self.task_loader = task_loader
        self.scope_loader = scope_loader

    def read(self, *, benchmark_id=None, task_id=None, route=None, q="", page=1, page_size=50):
        if route is not None and route not in ROUTES:
            raise HTTPException(422, "Unknown generation route")
        if type(page) is not int or page < 1 or page > 100000 or type(page_size) is not int or not 1 <= page_size <= 100:
            raise HTTPException(422, "Invalid capability pagination")
        for name, value, maximum in (("benchmark_id", benchmark_id, 80), ("task_id", task_id, 240), ("q", q, 240)):
            if value is not None and (not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value)):
                raise HTTPException(422, "Invalid capability filter: " + name)
        initial, benchmarks = self.task_loader()
        rows = {(row["benchmark_id"], row["task_id"], row["task_version_id"]): deepcopy(row) for row in initial}
        errors = []
        try:
            decisions = self.scope_loader()
        except (ValueError, OSError, KeyError, TypeError) as exc:
            decisions = []
            errors.append({"source": "scope", "error": str(exc)[:500]})
        deferred_scopes = {item["benchmark_id"]: item for item in decisions if item["state"] == "user_deferred"}
        for benchmark in benchmarks:
            benchmark["deferred"] = benchmark["id"] in deferred_scopes
        registered_scopes = {item["id"] for item in benchmarks if item.get("generation_adapter_registered") is not False}
        try:
            catalog = peek_catalog(self.generation)
        except (ValueError, RuntimeError, OSError) as exc:
            catalog = {"items": [], "catalog_status": {"state": "error", "error": str(exc)[:500],
                "checked_at": None, "refreshing": False, "cached": False, "stale": True}}
        catalog_status = deepcopy(catalog["catalog_status"])
        for recipe in catalog.get("items", []):
            if recipe.get("benchmark_id") in deferred_scopes:
                continue
            projected = recipe_operation(recipe, catalog_status)
            if projected is None:
                continue
            key = (recipe["benchmark_id"], recipe["task_id"], None)
            row = rows.setdefault(key, task_row(key[0], key[1], scope="custom" if key[0] in {"portable", "custom"} else "benchmark"))
            append(row, *projected)
        try:
            models = [item for item in self.models.list() if item.get("status") == "READY" and item.get("model_kind") == "vision_language_action"
                      and item.get("algorithm") in MODELS and native_execution_requirement(item) is None]
            # Do not expose weights, paths, arbitrary metadata or executable commands.
            models = [{"id": item["id"], "name": item.get("name") or item["id"],
                       **{key: item.get(key) for key in ("algorithm", "execution_profile", "io_profile_id")}} for item in models]
        except (ValueError, OSError, sqlite3.Error) as exc:
            models = []
            errors.append({"source": "models", "error": str(exc)[:500]})
        try:
            resources = resource_metadata(self.resource_repo)
        except (ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            resources = {"tasks": [], "invalid_instance_credentials": 0}
            errors.append({"source": "resources", "error": str(exc)[:500]})
        for task in resources["tasks"]:
            ref, instances = task["task"], task["instances"]
            key = ("custom", ref["resource_id"], ref["version_id"])
            row = rows.setdefault(key, task_row("custom", ref["resource_id"], task["name"], scope="custom", version=ref["version_id"]))
            row.update(task_ref=ref, recorded_instance_count=len(instances))
            for route_id, kind, label in (("expert", "expert_generate", "固定实例 Panda 专家"), ("model", "model_collect", "固定实例真实 VLA 采集")):
                ready = bool(instances) and (route_id == "expert" or bool(models))
                reason = ("有已保存的实例采样凭据；需重新核验实例、环境和执行身份。" if instances else "需要先保存本机 Panda 组合任务实例；普通任务登记不授予生成资格。")
                if route_id == "model":
                    reason += (" 模型 READY 来自已保存元数据，本次未重新加载或验证权重。" if models else " 尚无元数据标记 READY 的 VLA 模型。")
                    reason += " 成功和完整正常失败分别发布，异常不发布。"
                entry = {"kind": "resource_expert" if route_id == "expert" else "model_collection", "task_ref": ref}
                if instances:
                    entry["instance_ref"] = instances[0]["instance"]
                item = operation(f"{kind}:{ref['version_id']}", kind, label,
                    status="available" if ready else "blocked", reason=reason, scope="custom",
                    implementation_kind="fixed_instance_expert" if route_id == "expert" else "real_vla_collection",
                    method="EXPERT_SCRIPT" if route_id == "expert" else "MODEL_COLLECTION",
                    entrypoint=entry, local_execution="shared_cpu_qualified" if route_id == "expert" else "exclusive",
                    creates_new=True)
                item["recorded_instance_count"] = len(instances)
                if route_id == "model":
                    item["recorded_ready_models"] = models
                append(row, route_id, item)
        try:
            sources = self.source_registry.list()["items"]
        except (ValueError, OSError, KeyError) as exc:
            sources = []
            errors.append({"source": "official_sources", "error": str(exc)[:500]})
        for source in sources:
            benchmark = source["benchmark_id"]
            if benchmark in deferred_scopes:
                continue
            evidence = source.get("evidence", {})
            documented = (evidence.get("kind") == "REPOSITORY_REVIEWED_SOURCE"
                          and bool(evidence.get("registry_path")) and bool(evidence.get("registry_sha256"))
                          and bool(evidence.get("source_record_sha256")))
            proof = [{"kind": evidence["kind"], "path": evidence["registry_path"],
                      "sha256": evidence["registry_sha256"], "source_record_sha256": evidence["source_record_sha256"]}] if documented else []
            for task_id_value in source["task_ids"]:
                key = (benchmark, task_id_value, None)
                row = rows.setdefault(key, task_row(benchmark, task_id_value))
                append(row, "data", operation("official-source:" + source["id"], "official_acquire", "登记并获取固定官方原文件",
                    status="available" if documented else "unknown", reason="固定发布来源已登记；获取仍需版本、预算和文件检查，不代表文件已在本机或任务已成功。",
                    implementation_kind="official_file_acquisition", entrypoint={"kind": "official_source", "source_id": source["id"]},
                    official_support="documented" if documented else "unknown", evidence=proof))
        for row in rows.values():
            deferred = row["benchmark_id"] in deferred_scopes
            if not deferred and (row["benchmark_id"] in registered_scopes or row["benchmark_id"] in {"custom", "portable"}):
                append(row, "data", operation("import:" + row["id"], "import", "独立导入已有示范 ZIP",
                    status="available", reason="通用平台 ZIP 导入入口；任务/profile 与文件格式独立检查，不承诺此任务可原生回放，不创建生成作业。",
                    scope="custom", implementation_kind="format_only_import", entrypoint={"kind": "dataset_import"}))
            for group in row["routes"]:
                if not group["operations"]:
                    group["operations"] = [operation(f"unknown:{row['id']}:{group['id']}", "unconfigured", ROUTE_LABELS[group["id"]], scope=row["scope"])]
                if deferred:
                    for item in group["operations"]:
                        decision = deferred_scopes[row["benchmark_id"]]
                        item.update(status="user_deferred", reason=decision["reason"], entrypoint=None,
                                    scope_decision=deepcopy(decision))
                group["operations"].sort(key=lambda item: item["id"])
        existing = {item["id"] for item in benchmarks}
        for benchmark in sorted({row["benchmark_id"] for row in rows.values()} - existing):
            benchmarks.append({"id": benchmark, "name": "自定义任务" if benchmark == "custom" else benchmark,
                               "total_tasks": len({row["task_id"] for row in rows.values() if row["benchmark_id"] == benchmark}), "deferred": False})
        if benchmark_id and benchmark_id not in {item["id"] for item in benchmarks}:
            raise HTTPException(422, "Unknown benchmark filter")
        selected = []
        for row in sorted(rows.values(), key=lambda item: (item["benchmark_id"], item["task_id"], item["task_version_id"] or "")):
            if benchmark_id and row["benchmark_id"] != benchmark_id or task_id and row["task_id"] != task_id:
                continue
            if q and q.casefold() not in (row["task_name"] + " " + row["task_id"] + " " + row["benchmark_id"]).casefold():
                continue
            if route and not any(item["kind"] != "unconfigured" or item["status"] == "user_deferred"
                                 for group in row["routes"] if group["id"] == route for item in group["operations"]):
                continue
            selected.append(row)
        start = (page - 1) * page_size
        return {"schema_version": "generation-route-index.v1", "read_only": True, "execution_authority": False,
                "catalog_status": catalog_status, "metadata_errors": errors, "scope_decisions": decisions,
                "resource_metadata": {"invalid_instance_credentials": resources["invalid_instance_credentials"]},
                "total": len(selected), "page": page, "page_size": page_size,
                "benchmarks": benchmarks, "items": selected[start:start + page_size],
                "notes": [PREFLIGHT, "四路线分别计量：官方专家 PPO 属于专家；真实 VLA 采集单列；获取、导入与重放不是新原始示范。",
                          "空路线表示依据尚未核定，不推断官方未提供。目录过期或错误时保留原状态。"]}


def mount_generation_workbench_api(app, service):
    @app.get("/api/generation-capabilities")
    def capabilities(benchmark_id: str | None = Query(default=None, max_length=80),
                     task_id: str | None = Query(default=None, max_length=240),
                     route: Literal["expert", "model", "augmentation", "data"] | None = None,
                     q: str = Query(default="", max_length=240),
                     page: int = Query(default=1, ge=1, le=100000),
                     page_size: int = Query(default=50, ge=1, le=100)):
        return service.read(benchmark_id=benchmark_id, task_id=task_id, route=route, q=q, page=page, page_size=page_size)
