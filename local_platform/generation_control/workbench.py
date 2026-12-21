"""Read-only route discovery, outside every native worker identity boundary.

This projection never probes a runtime, refreshes a catalog, verifies weights,
or authorizes execution. All actions lead to existing preflight workflows.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Query

from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, manifest
from local_platform.generation_control.capabilities import METHOD_ROUTE, build_matrix, current_verification, declared_recipes, load_audit, same_binding


ROOT = Path(__file__).resolve().parents[2]
ROUTES = ("expert", "replay", "augmentation")
ROUTE_LABELS = {"expert": "原生专家", "replay": "示范回放", "augmentation": "原生示范扩增"}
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
    """Read checked-in task declarations, retaining all six denominators."""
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
    """Use the published projection when configured. Never launch a local refresh."""
    releases = getattr(generation, "releases", None)
    if releases is not None:
        try:
            return releases.snapshot(None)
        except (ValueError, RuntimeError, OSError) as exc:
            raise RuntimeError("当前发布目录暂不可读，请稍后重试") from exc
    display = getattr(generation, "display", None)
    if display is None:
        return {"items": [], "catalog_status": {"state": "loading", "checked_at": None,
                "error": None, "refreshing": False, "cached": False, "stale": True}}
    with display._lock:
        return display._snapshot()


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
    if legacy_augment or custom:
        return None
    scope = "benchmark"
    kind = {"expert": "expert_generate", "augmentation": "augment", "replay": "replay"}[route]
    implementation = ("expert_policy" if method == "POLICY_ROLLOUT" else
                      "source_replay" if method == "SOURCE_REPLAY" else
                      "recipe_augmentation" if method == "DEMO_AUGMENT" else "expert_script")
    reason = recipe.get("description") if recipe.get("available") else recipe.get("reason")
    reason = reason or "此配方等待本机条件和当前执行身份复核。"
    if catalog_status.get("stale") or catalog_status.get("error"):
        reason = "历史目录快照；" + reason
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
    def __init__(self, generation, *, task_loader=metadata_catalog, scope_loader=scope_decisions,
                 audit_loader=load_audit):
        self.generation = generation
        self.task_loader = task_loader
        self.scope_loader = scope_loader
        self.audit_loader = audit_loader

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
        try:
            catalog = peek_catalog(self.generation)
        except (ValueError, RuntimeError, OSError) as exc:
            catalog = {"items": [], "catalog_status": {"state": "error", "error": str(exc)[:500],
                "checked_at": None, "refreshing": False, "cached": False, "stale": True}}
        catalog_status = deepcopy(catalog["catalog_status"])
        declarations = {}
        audit, matrix = None, []
        try:
            declarations = {item["id"]: item for item in declared_recipes()}
            audit = self.audit_loader()
            matrix = build_matrix(audit, list(declarations.values()), catalog)
        except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
            audit = None
            errors.append({"source": "native_methods", "error": str(exc)[:500]})
        official = {item["id"]: item["methods"] for item in audit["benchmarks"]} if audit else {}
        recipes = list(catalog.get("items", []))
        snapshot_ids = {item["id"] for item in recipes}
        for declared in declarations.values():
            if declared["id"] not in snapshot_ids and (declared["benchmark_id"], declared["task_id"], None) in rows:
                recipes.append({**declared, "available": False, "validation_status": "unchecked",
                                "reason": "平台已接入；当前环境尚未取得此配方的检查结果，配置后须预检。"})
        for recipe in recipes:
            if recipe.get("benchmark_id") in deferred_scopes:
                continue
            projected = recipe_operation(recipe, catalog_status)
            if projected is None:
                continue
            route_id, item = projected
            item["platform_integrated"] = same_binding(recipe, declarations.get(recipe["id"], {}))
            item["current_verification"] = current_verification(recipe if item["platform_integrated"] else {}, catalog_status)
            method_audit = official.get(recipe["benchmark_id"], {}).get(route_id)
            if item["platform_integrated"] and method_audit:
                item.update(official_support=method_audit["status"], evidence=deepcopy(method_audit["evidence"]),
                            official_note=method_audit["note"])
            key = (recipe["benchmark_id"], recipe["task_id"], None)
            row = rows.setdefault(key, task_row(key[0], key[1], scope="custom" if key[0] in {"portable", "custom"} else "benchmark"))
            append(row, *projected)
        for row in rows.values():
            deferred = row["benchmark_id"] in deferred_scopes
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
                "native_methods": matrix, "native_methods_reviewed_on": audit["reviewed_on"] if audit else None,
                "total": len(selected), "page": page, "page_size": page_size,
                "benchmarks": benchmarks, "items": selected[start:start + page_size],
                "notes": [PREFLIGHT, "仅保留原生专家、示范回放与原生示范扩增；回放不计为新增独立原始示范。",
                          "空路线表示依据尚未核定，不推断官方未提供。目录过期或错误时保留原状态。"]}


def mount_generation_workbench_api(app, service):
    @app.get("/api/generation-capabilities")
    def capabilities(benchmark_id: str | None = Query(default=None, max_length=80),
                     task_id: str | None = Query(default=None, max_length=240),
                     route: Literal["expert", "replay", "augmentation"] | None = None,
                     q: str = Query(default="", max_length=240),
                     page: int = Query(default=1, ge=1, le=100000),
                     page_size: int = Query(default=50, ge=1, le=100)):
        return service.read(benchmark_id=benchmark_id, task_id=task_id, route=route, q=q, page=page, page_size=page_size)
