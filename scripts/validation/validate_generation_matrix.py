#!/usr/bin/env python3
"""Run serial, bounded native capability acceptance without opening any gates.

The output directory is immutable between attempts. Resume skips finished recipe
reports and checks the implementation/runtime identities before continuing. A
stop file allows GPU handoff between recipes; running workers retain their budget.
The live activity check is an offline coordination preflight for generations and
runs only. It does not inspect capture sessions or acquire a cross-process GPU
lock; exclusive GPU access must be coordinated externally before execution.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.validation.http_client import PlatformHTTP
TERMINAL = {"succeeded", "partial", "failed", "cancelled", "canceled", "interrupted", "completed"}
EVIDENCE_PENDING = "该任务／方法／后端尚未完成当前版本的完整轨迹生成验收"


def live_idle(base_url, *, token_file=None):
    """Reject observed generation/run activity; this is not a global GPU lock."""
    client = PlatformHTTP(base_url, token_file)
    for endpoint in ("/api/generations", "/api/runs"):
        with client.open(endpoint, timeout=15) as response:
            result = json.load(response)
        items = result.get("items") if isinstance(result, dict) else result
        if not isinstance(items, list):
            raise ValueError("Unexpected live activity response: " + endpoint)
        active = [item.get("id") for item in items if item.get("status") not in TERMINAL]
        if active:
            raise RuntimeError("Live GPU workload active: " + repr(active))


def select_recipes(catalog, benchmark, prerequisite=None, minimum_episodes=2):
    selected, blocked = [], []
    for recipe in catalog["items"]:
        if recipe["benchmark_id"] not in benchmark:
            continue
        reason = recipe.get("reason", "")
        if reason and reason != EVIDENCE_PENDING:
            blocked.append({"recipe_id": recipe["id"], "reason": reason})
            continue
        if prerequisite is not None:
            report = prerequisite / (recipe["id"] + ".json")
            previous = json.loads(report.read_text()) if report.is_file() else {}
            if (previous.get("status") != "passed" or previous.get("accepted_episodes", 0) < minimum_episodes
                    or previous.get("identity_sha256") != recipe["identity_sha256"]):
                blocked.append({"recipe_id": recipe["id"], "reason": "Missing successful prerequisite for current identity"})
                continue
        selected.append(recipe)
    return selected, blocked


def prepare_directory(directory, runtime, identities, resume):
    directory, runtime = directory.resolve(), runtime.resolve()
    if directory == runtime / ".local-data" or (directory / "platform.sqlite3").exists():
        raise ValueError("Use an isolated validation directory, never the live data directory")
    snapshot = directory / "matrix.json"
    if snapshot.exists():
        if not resume:
            raise ValueError("Output already exists; use a new directory or --resume")
        previous = json.loads(snapshot.read_text())
        if previous["identities"] != identities:
            raise ValueError("Resume implementation/runtime identity changed; use a new output directory")
        return previous
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("New matrix output must be empty")
    directory.mkdir(parents=True, exist_ok=True)
    return {"schema_version": "generation-matrix-validation.v1", "created_at": datetime.now(timezone.utc).isoformat(),
            "identities": identities, "status": "prepared", "results": [], "gate_modified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, default=ROOT)
    parser.add_argument("--benchmark", choices=("maniskill", "robotwin"), action="append", required=True)
    parser.add_argument("--episodes", type=int, default=2)
    parser.add_argument("--max-candidates", type=int, default=8)
    parser.add_argument("--max-wall-seconds", type=int, default=240)
    parser.add_argument("--max-steps", type=int, default=2000)
    parser.add_argument("--max-bytes", type=int, default=2 * 1024**3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--prerequisite", type=Path, help="Prior two-episode reports, required for larger batches")
    parser.add_argument("--live-url", default="http://127.0.0.1:8080")
    parser.add_argument("--auth-token-file", type=Path, help="Access token file for the target platform instance")
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--execute", action="store_true", help="Execute native workers; default only prepares preflight")
    args = parser.parse_args(argv)
    if args.episodes < 1 or args.max_candidates < args.episodes or min(args.max_wall_seconds, args.max_steps, args.max_bytes) < 1:
        parser.error("Budgets must be positive and candidate budget must cover target")
    if args.episodes > 2 and args.prerequisite is None:
        parser.error("Batches larger than two episodes require --prerequisite")
    args.output, args.runtime_root = args.output.resolve(), args.runtime_root.resolve()
    os.environ["SIM_PLATFORM_RUNTIME_ROOT"] = str(args.runtime_root.resolve())
    from local_platform.generation.catalog import get_catalog
    from local_platform.data_assets.dataset import atomic_json
    catalog = get_catalog({}, refresh=True)
    recipes, blocked = select_recipes(catalog, args.benchmark, args.prerequisite)
    identities = {recipe["id"]: recipe["identity_sha256"] for recipe in recipes}
    report = prepare_directory(args.output, args.runtime_root, identities, args.resume)
    budgets = {key: getattr(args, key) for key in
               ("episodes", "max_candidates", "max_wall_seconds", "max_steps", "max_bytes", "seed")}
    if report.get("budgets", budgets) != budgets:
        parser.error("Resume budgets changed; use a new output directory")
    report.update(blocked=blocked, budgets=budgets)
    atomic_json(args.output / "matrix.json", report)
    if not args.execute:
        print(json.dumps({"selected": len(recipes), "blocked": len(blocked), "status": "prepared"}))
        return 0
    report["status"] = "running"
    report["results"] = []
    try:
        for recipe in recipes:
            recipe_id = recipe["id"]
            result_path = args.output / (recipe_id + ".json")
            if result_path.exists():
                result = json.loads(result_path.read_text())
                report["results"].append({"recipe_id": recipe_id, **{key: result.get(key) for key in
                    ("status", "accepted_episodes", "attempted_candidates", "rejected_candidates", "error")}})
                continue
            if args.stop_file and args.stop_file.exists():
                report["status"] = "stopped_between_recipes"
                break
            current = next((item for item in get_catalog({}, refresh=True)["items"]
                            if item["id"] == recipe_id), None)
            if current is None or current["identity_sha256"] != identities[recipe_id]:
                raise ValueError("Recipe identity changed during matrix execution: " + recipe_id)
            if current.get("reason") not in {"", EVIDENCE_PENDING}:
                raise ValueError("Recipe dependency changed during matrix execution: " + recipe_id)
            live_idle(args.live_url, token_file=args.auth_token_file)
            command = [sys.executable, str(ROOT / "scripts/validation/validate_generation_capability.py"),
                       "--recipe-id", recipe_id, "--data-dir", str(args.output / "data"),
                       "--runtime-root", str(args.runtime_root), "--report", str(result_path),
                       "--evidence-output", str(args.output / "evidence.json")]
            for name in ("episodes", "max_candidates", "max_wall_seconds", "max_steps", "max_bytes", "seed"):
                command.extend(["--" + name.replace("_", "-"), str(getattr(args, name))])
            print(json.dumps({"recipe_id": recipe_id, "status": "running"}), flush=True)
            environment = os.environ.copy()
            environment.pop("SIM_PLATFORM_AUTH_TOKEN", None)
            environment["PYTHONPATH"] = str(ROOT) + os.pathsep + environment.get("PYTHONPATH", "")
            with (args.output / (recipe_id + ".log")).open("x") as log:
                process = subprocess.run(command, cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT)
            result = json.loads(result_path.read_text()) if result_path.exists() else {
                "status": "failed", "error": "Validator exited without a report", "exit_code": process.returncode}
            if not result_path.exists():
                atomic_json(result_path, result)
            compact = {"recipe_id": recipe_id, **{key: result.get(key) for key in
                       ("status", "accepted_episodes", "attempted_candidates", "rejected_candidates", "error")}}
            report["results"].append(compact)
            atomic_json(args.output / "matrix.json", report)
            print(json.dumps(compact, ensure_ascii=False), flush=True)
        else:
            report["status"] = "completed_with_failures" if blocked or any(r["status"] != "passed" for r in report["results"]) else "passed"
    except Exception as exc:
        report.update(status="stopped", error=str(exc))
        raise
    finally:
        report["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_json(args.output / "matrix.json", report)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
