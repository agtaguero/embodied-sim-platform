#!/usr/bin/env python3
"""Execute a bounded native expert validation in its installed runtime.

Run with the selected benchmark's interpreter, after scheduling exclusive GPU
access. This is real generation, never an import-only readiness probe.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", choices=["maniskill", "robotwin"], required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, default=ROOT / ".runtimes",
                        help="Runtime installation root containing envs/sources/assets (project/.runtimes)")
    parser.add_argument("--target", type=int, default=1)
    parser.add_argument("--max-candidates", type=int, default=3)
    parser.add_argument("--max-steps", type=int, default=500)
    parser.add_argument("--max-wall-seconds", type=int, default=180)
    parser.add_argument("--max-bytes", type=int, default=512 * 1024 * 1024)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--task-config", choices=["clean", "randomized"], default="clean")
    args = parser.parse_args()
    args.output = args.output.resolve()
    if any(value < 1 for value in (args.target, args.max_candidates, args.max_steps, args.max_wall_seconds, args.max_bytes)):
        parser.error("budgets must be positive")
    if args.max_candidates < args.target:
        parser.error("candidate budget must cover target")
    if args.seed < 0:
        parser.error("seed must be nonnegative")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("validation output directory must be new or empty")
    args.output.mkdir(parents=True, exist_ok=True)
    runtime_root = args.runtime_root.absolute()
    if args.benchmark == "maniskill":
        from local_platform.runners.maniskill import task_metadata
        robot = task_metadata(args.task)["default_robot"]
        provider = "maniskill_motionplanning"
        recipe = {"id": f"maniskill.{args.task}.script.v1", "task_id": args.task, "benchmark_id": args.benchmark,
                  "backend_id": "sapien", "method": "SCRIPT_PLANNER", "provider": provider, "control_mode": "pd_joint_pos",
                  "robot_id": robot, "release": "native-generation.v1", "robotwin_task_config": args.task_config}
        execution = {"python": sys.executable, "runtime_root": str(runtime_root), "project_root": str(runtime_root.parent),
                     "source_path": str(runtime_root / "sources/maniskill-source"), "asset_root": str(runtime_root / "assets/maniskill"),
                     "cache_root": str(runtime_root.parent / ".cache")}
    else:
        from local_platform.generation.catalog import resolve_recipe
        os.environ["SIM_PLATFORM_RUNTIME_ROOT"] = str(runtime_root.parent)
        recipe_id = f"robotwin.{args.task}.{args.task_config}.script.v1"
        recipe = resolve_recipe({}, recipe_id)
        if not recipe or not recipe["dependencies_ready"]:
            parser.error(recipe["reason"] if recipe else "Unknown RoboTwin recipe: " + recipe_id)
        provider = recipe["provider"]
        execution = dict(recipe["execution"])
        if Path(sys.prefix).resolve() != Path(execution["python"]).parent.parent.resolve():
            parser.error("Use the selected RoboTwin runtime interpreter")
    spec = {
        "request": {"target_episodes": args.target, "max_candidates": args.max_candidates,
                    "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds,
                    "max_bytes": args.max_bytes, "seed": args.seed},
        "recipe": recipe,
        "execution": execution,
    }
    if args.benchmark == "robotwin":
        spec["request"]["purpose"] = "NATIVE_VALIDATION"
    from local_platform.generation.provider_registry import code_sources, load_provider
    provider_files = [ROOT / name for name in code_sources(provider)]
    spec["execution"]["provider_source_sha256"] = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in provider_files}
    packages = ("numpy", "scipy", "mplib", "sapien", "torch", "mani-skill" if args.benchmark == "maniskill" else "nvidia-curobo")
    spec["execution"]["runtime_package_versions"] = {name: importlib.metadata.version(name) for name in packages}
    spec["sha256"] = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    (args.output / "spec.json").write_text(json.dumps(spec, indent=2) + "\n")
    events = []
    def emit(kind, **record):
        event = {"event": kind, **record}
        events.append(event)
        with (args.output / "events.jsonl").open("a") as stream:
            stream.write(json.dumps(event) + "\n")
        print(json.dumps(event), flush=True)
    report = load_provider(provider).generate(spec, args.output, emit)
    report.update(spec_sha256=spec["sha256"], benchmark=args.benchmark, task=args.task,
                  interpreter=sys.executable, verification_scope="real native expert generation and T+1/T dataset writing")
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["accepted_episodes"] >= args.target else 1


if __name__ == "__main__":
    raise SystemExit(main())
