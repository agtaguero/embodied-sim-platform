"""Source-audited native methods, declared integrations and snapshot evidence.

This read-only projection does not probe runtimes or grant execution permission.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from local_platform.generation.acceptance import evidence_meets_minimum
from local_platform.generation.catalog import recipe_definitions
from local_platform.native.content import digest

ROOT = Path(__file__).resolve().parents[2]
METHOD_ROUTE = {"SCRIPT_PLANNER": "expert", "EXPERT_SCRIPT": "expert", "POLICY_ROLLOUT": "expert",
                "DEMO_AUGMENT": "augmentation", "SOURCE_REPLAY": "replay"}
BINDING_FIELDS = ("id", "benchmark_id", "task_id", "provider", "method", "robot_id", "control_mode", "backend_id")


def load_audit(root=ROOT):
    root = Path(root)
    audit = json.loads((root / "config/generation-workbench/native-methods.json").read_text())
    if audit["schema_version"] != "native-method-audit.v1":
        raise ValueError("Unsupported native method audit")
    records = audit["benchmarks"]
    if {item["id"] for item in records} != {"maniskill", "robotwin", "robocasa", "libero", "simpler", "robodojo"} or len(records) != 6:
        raise ValueError("Native method audit must retain all six benchmarks")
    for item in records:
        for lock in item["locks"]:
            if hashlib.sha256((root / lock["path"]).read_bytes()).hexdigest() != lock["sha256"]:
                raise ValueError("Native method audit needs review after lock change: " + item["id"])
        if set(item["methods"]) != {"expert", "replay", "augmentation"}:
            raise ValueError("Native method audit must retain three methods")
        for method in item["methods"].values():
            if method["status"] not in {"documented", "not_found", "not_provided", "debug_only"}:
                raise ValueError("Unknown official method status")
            method["evidence"] = [deepcopy(item["evidence"][index]) for index in method["evidence"]]
    return audit


def same_binding(recipe, declared):
    if not declared:
        return False
    if "declaration_sha256" in recipe:
        return (recipe["declaration_sha256"] == digest(declared)
                and all(recipe[key] == value for key, value in declared.items() if key in recipe))
    return all(recipe.get(key) == value for key, value in declared.items())


def current_verification(recipe, status):
    # Published recipes advance independently. Polling for another input
    # version does not invalidate a ready recipe in this same observation.
    ready = (status.get("verification_scope") == "PUBLISHED_INPUT_VERSION"
             and recipe.get("preparation_state") == "ready")
    if (status.get("stale") or status.get("cached") or status.get("error")
            or (status.get("refreshing") and not ready)):
        return "stale"
    if status.get("state") != "ready" or not status.get("checked_at"):
        return "unknown"
    if not recipe:
        return "unverified"
    if "validation_evidence" not in recipe and recipe.get("declaration_sha256"):
        return "verified" if (recipe.get("available") is True and recipe.get("identity_sha256")
                              and recipe.get("validation_evidence_verified") is True) else "unverified"
    evidence = recipe.get("validation_evidence") or {}
    if (recipe.get("available") is True and recipe.get("identity_sha256")
            and evidence.get("identity_sha256") == recipe["identity_sha256"]
            and evidence_meets_minimum(evidence, official_mimicgen=recipe.get("method") == "DEMO_AUGMENT")):
        return "verified"
    return "unverified"


def build_matrix(audit, declarations, catalog):
    snapshots = {item["id"]: item for item in catalog.get("items", [])}
    status = catalog["catalog_status"]
    result = []
    for benchmark in audit["benchmarks"]:
        row = {key: deepcopy(benchmark[key]) for key in ("id", "version", "locks")}
        row["methods"] = []
        for route in ("expert", "replay", "augmentation"):
            declared = [item for item in declarations if item["benchmark_id"] == row["id"] and METHOD_ROUTE[item["method"]] == route]
            bindings = []
            for item in declared:
                snapshot = snapshots.get(item["id"], {})
                if not same_binding(snapshot, item):
                    snapshot = {}
                bindings.append({**{key: deepcopy(item[key]) for key in BINDING_FIELDS},
                                 "current_verification": current_verification(snapshot, status)})
            verified = sum(item["current_verification"] == "verified" for item in bindings)
            verification = "verified" if bindings and verified == len(bindings) else current_verification({}, status)
            row["methods"].append({"route": route, "official": deepcopy(benchmark["methods"][route]),
                "integrated_recipe_count": len(bindings), "integrated_task_count": len({item["task_id"] for item in bindings}),
                "verified_recipe_count": verified, "verification_state": verification, "bindings": bindings})
        result.append(row)
    return result


def declared_recipes():
    return [item for item, _runtime in recipe_definitions()]


def declared_recipe(recipe_id):
    for recipe, _runtime in recipe_definitions():
        if recipe["id"] == recipe_id:
            return recipe
    raise ValueError("生成配方不存在")
