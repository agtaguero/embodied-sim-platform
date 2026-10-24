"""Versioned generation capabilities, independent of evaluation readiness.

The API probes package metadata only. Native simulators remain in workers.
An installed expert is not a published generation capability: real episode
evidence matching its implementation and runtime is required for admission.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import functools
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from local_platform.benchmark_catalog import ACTIVE_BENCHMARKS, manifest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_PATH = ROOT / "docs/validation/validation-generation-capabilities.json"
SOLVERS = ("PickCube-v1", "PushCube-v1", "StackCube-v1", "PegInsertionSide-v1",
           "PlugCharger-v1", "PlaceSphere-v1", "PullCubeTool-v1", "LiftPegUpright-v1",
           "PullCube-v1", "DrawTriangle-v1", "DrawSVG-v1", "StackPyramid-v1")
PROVIDER_FILES = {
    "maniskill_motionplanning": ["native.py", "native_maniskill.py"],
    "robotwin_expert": ["native.py", "native_robotwin.py"],
    "portable_mujoco": ["portable.py"],
    "portable_isaacsim": ["portable.py"],
}


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def code_identity(provider):
    base = ROOT / "local_platform/generation"
    names = ["dataset.py", "worker.py", *PROVIDER_FILES.get(provider, [])]
    paths = {base / name for name in names}
    if provider in {"maniskill_motionplanning", "robotwin_expert"}:
        benchmark = "maniskill" if provider == "maniskill_motionplanning" else "robotwin"
        paths.add(ROOT / "local_platform/runners" / (benchmark + ".py"))
        paths.add(ROOT / "config/runtime-specs" / benchmark / "tasks.json")
        if benchmark == "robotwin":
            paths.add(ROOT / "local_platform/runners/robocasa.py")
    # Providers may keep robot descriptions or helpers in a private subpackage.
    for prefix in ("portable", "native_common") if provider.startswith("portable_") else ("native_common",):
        paths.update(path for path in base.glob(prefix + "*") if path.is_file())
        folder = base / prefix
        if folder.is_dir():
            paths.update(path for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    return canonical_hash({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                           if path.is_file() else "missing" for path in sorted(paths)})


def runtime_root():
    return Path(os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", str(ROOT)))


@functools.lru_cache(maxsize=32)
def probe(python, packages, source, expected_revision, bucket):
    if not Path(python).is_file() or not os.access(python, os.X_OK):
        return {"available": False, "reason": "生成运行环境尚未安装", "python": python}
    script = """import importlib.metadata as m,json,sys,hashlib
versions={}
for name in json.loads(sys.argv[1]):
 try: versions[name]=m.version(name)
 except m.PackageNotFoundError: versions[name]=None
source_hashes={}
if versions.get('mani-skill'):
 dist=m.distribution('mani-skill')
 for file in dist.files or []:
  if str(file).startswith('mani_skill/') and str(file).endswith('.py'):
   path=dist.locate_file(file)
   if path.is_file(): source_hashes[str(file)]=hashlib.sha256(path.read_bytes()).hexdigest()
result={'python_version':sys.version.split()[0], 'versions':versions}
if source_hashes: result['native_source_sha256']=hashlib.sha256(json.dumps(source_hashes,sort_keys=True).encode()).hexdigest()
print(json.dumps(result))
"""
    try:
        result = subprocess.run([python, "-c", script, json.dumps(packages)], text=True,
                                capture_output=True, timeout=20)
        if result.returncode:
            raise ValueError("运行时元数据检查失败：" + (result.stderr or result.stdout)[-400:])
        info = json.loads(result.stdout.strip().splitlines()[-1])
        missing = [name for name in packages if not info["versions"].get(name)]
        reason = "缺少生成依赖：" + ", ".join(missing) if missing else ""
        info.update(python=python, source_path=source)
        if expected_revision and not reason:
            revision = subprocess.run(["git", "-C", source, "rev-parse", "HEAD"],
                                      capture_output=True, text=True, timeout=10)
            dirty = subprocess.run(["git", "-C", source, "status", "--porcelain", "--untracked-files=no"],
                                   capture_output=True, text=True, timeout=10)
            if revision.returncode or dirty.returncode or revision.stdout.strip() != expected_revision or dirty.stdout.strip():
                reason = "生成器原生源码与固定版本不一致，或有未提交修改"
            info["source_commit"] = revision.stdout.strip()
        return {**info, "available": not reason, "reason": reason}
    except (ValueError, OSError, IndexError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": str(exc), "python": python}


def _runtime(config, runtime_id, packages, source_benchmark=None):
    root = runtime_root()
    settings = config.get("runtimes", {}).get(runtime_id, {})
    if not isinstance(settings, dict):
        settings = {"python": str(settings)}
    default = root / ".runtimes" / runtime_id / "bin/python"
    if runtime_id == "generation-mujoco":
        default = root / ".venv/bin/python"
    elif runtime_id == "generation-isaacsim":
        default = root / ".runtimes/isaaclab/bin/python"
    source = settings.get("source_path", str(root / ".runtimes" / f"{source_benchmark}-source") if source_benchmark else "")
    revision = manifest(source_benchmark).get("source", {}).get("revision", "") if source_benchmark else ""
    return probe(str(settings.get("python") or default), tuple(packages), source, revision, int(time.time() / 30))


def _evidence():
    try:
        value = json.loads(EVIDENCE_PATH.read_text())
        return value.get("recipes", {}) if value.get("schema_version") == "generation-capability-evidence.v1" else {}
    except (OSError, ValueError):
        return {}


def get_catalog(config=None, refresh=False):
    from .portable.task import task_identity
    config = config or {}
    if refresh:
        probe.cache_clear()
    definitions = {
        "maniskill": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "mplib"), None),
        "robotwin": ("robotwin", ("numpy", "sapien", "torch", "mplib", "nvidia-curobo"), "robotwin"),
        "mujoco": ("generation-mujoco", ("numpy", "mujoco"), None),
        "isaacsim": ("generation-isaacsim", ("numpy", "isaacsim", "mujoco"), None),
    }
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(_runtime, config, *args) for key, args in definitions.items()}
        runtime = {key: future.result() for key, future in futures.items()}
    if runtime["robotwin"]["available"]:
        try:
            from local_platform.runners.robotwin import source_identity
            runtime["robotwin"]["asset_identity"] = source_identity(runtime["robotwin"]["source_path"])["assets"]
        except (ValueError, RuntimeError, OSError) as exc:
            runtime["robotwin"].update(available=False, reason=str(exc))
    evidence = _evidence()
    identities = {provider: code_identity(provider) for provider in PROVIDER_FILES}
    items = []

    def add(recipe, runtime_key):
        execution = {key: value for key, value in runtime[runtime_key].items() if key not in {"available", "reason"}}
        execution.update(code_sha256=identities[recipe["provider"]], runtime_root=str(runtime_root()),
                         asset_root=str(runtime_root() / ".runtimes/assets/maniskill"),
                         cache_root=str(runtime_root() / ".cache"))
        fingerprint = canonical_hash({"recipe": recipe, "execution": execution})
        validation = evidence.get(recipe["id"], {})
        validated = (validation.get("status") == "passed" and validation.get("identity_sha256") == fingerprint
                     and validation.get("accepted_episodes", 0) > 0)
        reason = runtime[runtime_key].get("reason", "")
        if not reason and recipe["benchmark_id"] == "maniskill":
            from local_platform.runners.maniskill import missing_assets, task_metadata
            missing = missing_assets(task_metadata(recipe["task_id"]), runtime_root() / ".runtimes/assets/maniskill", recipe["robot_id"])
            if missing:
                reason = "缺少生成资产：" + ", ".join(missing)
        if not reason and recipe["benchmark_id"] == "robotwin":
            from local_platform.runners.robotwin import asset_reason
            task = next(task for task in manifest("robotwin")["tasks"] if task["id"] == recipe["task_id"])
            reason = asset_reason(Path(execution["source_path"]), task, recipe["robotwin_task_config"])
        if not reason and not validated:
            reason = "该任务／方法／后端尚未完成当前版本的完整轨迹生成验收"
        items.append({**recipe, "execution": execution, "identity_sha256": fingerprint,
                      "available": not reason, "reason": reason,
                      "validation_status": "validated" if validated and not reason else
                          "dependencies_checked" if runtime[runtime_key]["available"] else "missing_runtime",
                      "validation_evidence": validation if validated else None})

    task_map = {task["id"]: task for task in manifest("maniskill")["tasks"]}
    for task in SOLVERS:
        if task not in task_map:
            continue
        add({"id": f"maniskill.{task}.script.v1", "name": f"{task} · 原生运动规划",
             "benchmark_id": "maniskill", "task_id": task, "backend_id": "sapien",
             "method": "SCRIPT_PLANNER", "provider": "maniskill_motionplanning", "release": "1.0.0",
             "robot_id": task_map[task]["default_robot"], "control_mode": "pd_joint_pos", "sampling_preset": "native_initial_state",
             "description": "固定 Panda 原生规划器；采集真实 RGB、状态与每个控制周期的实际关节命令。"}, "maniskill")
    for task in manifest("robotwin")["tasks"]:
        for variant in ("clean", "randomized"):
            add({"id": f"robotwin.{task['id']}.{variant}.script.v1", "name": f"{task['name']} · {variant}",
                 "benchmark_id": "robotwin", "task_id": task["id"], "backend_id": "sapien",
                 "method": "SCRIPT_PLANNER", "provider": "robotwin_expert", "release": "1.0.0",
                 "robot_id": "aloha-agilex", "control_mode": "native_dense_joint_position_velocity",
                 "sampling_preset": variant, "robotwin_task_config": variant,
                 "description": "原生双臂专家；分别保存实际驱动命令和测量状态，保留全部物理子步。"}, "robotwin")
    for backend in ("mujoco", "isaacsim"):
        for method in ("SCRIPT_PLANNER", "DEMO_AUGMENT"):
            add({"id": f"portable.panda_push_cube.{backend}.{method.lower()}.v1",
                 "name": f"Panda 推方块 · {backend} · {'脚本生成' if method == 'SCRIPT_PLANNER' else '示范扩增'}",
                 "benchmark_id": "portable", "task_id": "portable_panda_push_cube_v1", "backend_id": backend,
                 "method": method, "provider": f"portable_{backend}", "release": "1.0.0",
                 "robot_id": "panda_7dof_primitive_pusher_v1", "control_mode": "joint_position", "sampling_preset": "object_xy",
                 "task_spec_sha256": task_identity(),
                 "source_transfer_policy": "SAME_BINDING", "source_required_fields":
                    ["command__ee_target_world_m", "obs__joint_position_rad", "state__cube_position_m", "state__tcp_position_m"] if method == "DEMO_AUGMENT" else [],
                 "description": "同一 Panda 运动链、简化碰撞几何和质量参数的推物体任务；独立任务，不等同于官方机器人资产或 Benchmark 成绩。"}, backend)

    coverage = []
    for benchmark in ACTIVE_BENCHMARKS:
        tasks = manifest(benchmark)["tasks"]
        recipes = [item for item in items if item["benchmark_id"] == benchmark]
        available = [item for item in recipes if item["available"]]
        coverage.append({"benchmark_id": benchmark, "total_tasks": len(tasks),
                         "implemented_script_tasks": len({item["task_id"] for item in recipes if item["method"] == "SCRIPT_PLANNER"}),
                         "validated_script_tasks": len({item["task_id"] for item in available if item["method"] == "SCRIPT_PLANNER"}),
                         "validated_augmentation_tasks": len({item["task_id"] for item in available if item["method"] == "DEMO_AUGMENT"}),
                         "remaining_reason": "人工示范扩增和跨引擎绑定须逐任务实现并验收；原生任务可评测不表示可合成。"})
    return {"items": items, "coverage": coverage, "schema_version": "generation-catalog.v1"}
