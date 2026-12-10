"""Local runtime inventory; never import a simulator into the API process."""
from __future__ import annotations

import functools
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import time
from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, manifest, manifest_digest, protocol_presets
from .runtime_paths import runtime_python, runtime_source
from local_platform.native.environment import allowed_environment

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("numpy", "gymnasium", "mujoco", "robosuite", "robocasa", "libero", "bddl", "gym", "mani-skill", "mani-skill2", "mani-skill2-real2sim", "simpler-env", "sapien", "torch", "mplib", "nvidia-curobo", "toppra", "grpcio", "protobuf")
DEFINITIONS = {
    "robocasa": ("RoboCasa365", "厨房原子与复合任务，按官方版本、场景及物体划分运行。", "mujoco", "MuJoCo / RoboCasa", ("robocasa", "robosuite", "mujoco")),
    "libero": ("LIBERO", "Spatial、Object、Goal、90、10 全套原生任务与官方初始状态。", "mujoco", "MuJoCo / LIBERO", ("libero", "robosuite", "mujoco")),
    "robotwin": ("RoboTwin 2.0", "双臂操作任务，支持标准与随机化场景配置。", "sapien", "SAPIEN / RoboTwin", ("sapien", "torch", "mplib", "nvidia-curobo")),
    "maniskill": ("ManiSkill", "原生正式任务目录；按任务选择机器人、观测与控制模式。", "sapien", "SAPIEN / ManiSkill", ("mani-skill", "sapien", "torch", "gymnasium")),
    "simpler": ("SimplerEnv", "Google Robot / WidowX：25 个官方别名与 47 个原生场景入口，覆盖有重叠；另可选官方环境参数预设。", "sapien", "SAPIEN / SimplerEnv", ("sapien", "gymnasium")),
}


def _paths(config: dict) -> dict[str, str]:
    defaults = {name: str(runtime_python(ROOT, name)) for name in ACTIVE_BENCHMARKS}
    for key, value in config.get("runtimes", {}).items():
        override = value.get("python") if isinstance(value, dict) else value
        if key in defaults and override:
            defaults[key] = str(override)
    return defaults


def source_path(benchmark_id: str, config: dict) -> str:
    value = config.get("runtimes", {}).get(benchmark_id, {})
    if not isinstance(value, dict):
        value = {}
    return str(value.get("source_path") or runtime_source(ROOT, f"{benchmark_id}-source"))


@functools.lru_cache(maxsize=64)
def _probe_python(path: str, freshness: int) -> dict:
    if not path or not Path(path).is_file():
        return {"python": path, "available": False, "packages": {}, "reason": "Python 环境尚未安装"}
    script = """import importlib.metadata as m,json,sys
result={'python':sys.executable,'python_version':sys.version.split()[0],'packages':{},'available':True,'reason':''}
for name in %r:
 try: result['packages'][name]=m.version(name)
 except m.PackageNotFoundError: pass
print(json.dumps(result))
""" % (PACKAGES,)
    try:
        result = subprocess.run([path, "-c", script], capture_output=True, text=True, timeout=10, env=allowed_environment())
        if result.returncode:
            raise RuntimeError(result.stderr[-500:] or f"exit {result.returncode}")
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, subprocess.TimeoutExpired, RuntimeError) as exc:
        return {"python": path, "available": False, "packages": {}, "reason": str(exc)[:500]}


def _inventory(config: dict) -> list[dict]:
    bucket = int(time.time() / 15)
    return [dict(_probe_python(path, bucket), id=key) for key, path in _paths(config).items()]


@functools.lru_cache(maxsize=8)
def _gpu(freshness: int) -> dict:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return {"available": False, "devices": [], "reason": "未找到 nvidia-smi"}
    try:
        result = subprocess.run([executable, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, env=allowed_environment())
        if result.returncode:
            return {"available": False, "devices": [], "reason": result.stderr.strip() or result.stdout.strip()}
        devices = []
        for line in result.stdout.strip().splitlines():
            name, memory, driver = [part.strip() for part in line.split(",", 2)]
            devices.append({"name": name, "memory_mb": int(memory), "driver_version": driver})
        return {"available": bool(devices), "devices": devices, "reason": ""}
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "devices": [], "reason": str(exc)}


def probe_system(config: dict) -> dict:
    gpu = _gpu(int(time.time() / 15))
    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            if key in ("MemTotal", "MemAvailable"):
                memory[key] = round(int(value.strip().split()[0]) / 1024**2, 2)
    except (OSError, ValueError):
        pass
    return {
        "platform": platform.platform(), "python": platform.python_version(),
        "python_version": platform.python_version(), "cpu_count": os.cpu_count(), "gpu": gpu,
        "gpu_available": gpu["available"], "gpu_error": gpu["reason"],
        "gpus": [dict(device, memory_total_mb=device["memory_mb"]) for device in gpu["devices"]],
        "memory_total_gb": memory.get("MemTotal"), "memory_available_gb": memory.get("MemAvailable"),
        "runtimes": _inventory(config),
        "mode": "local_process", "validation_kind": "environment_smoke_test",
    }


def display_system(config: dict) -> dict:
    """Cold local metadata without interpreter, GPU CLI or native subprocesses."""
    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            if key in ("MemTotal", "MemAvailable"):
                memory[key] = round(int(value.strip().split()[0]) / 1024**2, 2)
    except (OSError, ValueError):
        pass
    return {
        "platform": " ".join((platform.system(), platform.release(), platform.machine())),
        "python": platform.python_version(), "python_version": platform.python_version(),
        "cpu_count": os.cpu_count(), "gpu_available": False, "gpus": [],
        "gpu": {"available": False, "devices": [], "reason": "GPU 信息尚未检查"},
        "gpu_error": "GPU 信息尚未检查", "memory_total_gb": memory.get("MemTotal"),
        "memory_available_gb": memory.get("MemAvailable"),
        "runtimes": [{"id": key, "python": path, "source_path": source_path(key, config),
                      "available": False, "packages": {}, "reason": "运行环境尚未检查"}
                     for key, path in _paths(config).items()],
        "mode": "local_process", "validation_kind": "unchecked",
    }


def _catalog(config: dict, *, native_probe: bool) -> list[dict]:
    # Cold presentation must not initialize CUDA/renderers, or imply readiness
    # from installed package names. Only an explicit/strict inspection does so.
    inventory = ({item["id"]: item for item in _inventory(config)} if native_probe else
                 {key: {"python": path, "available": False, "packages": {},
                        "reason": "运行环境尚未检查，请点击检查运行环境"}
                  for key, path in _paths(config).items()})
    def build_entry(key):
        name, description, backend_id, backend_name, required = DEFINITIONS[key]
        runtime = inventory.get(key, {})
        versions = runtime.get("packages", {})
        reason = runtime.get("reason", "") if not runtime.get("available") else ""
        missing = [package for package in required if not versions.get(package)]
        if missing and native_probe:
            reason = "缺少依赖：" + ", ".join(missing)
        if key == "libero" and not reason and (versions.get("robosuite") != "1.4.0" or versions.get("mujoco") != "2.3.7"):
            reason = "LIBERO 需要固定的 robosuite 1.4.0 / MuJoCo 2.3.7"
        try:
            data = manifest(key)
            entries = [dict(task) for task in data["tasks"]]
            manifest_sha = manifest_digest(key)
        except (OSError, ValueError, KeyError) as exc:
            data, entries, manifest_sha = {}, [], None
            reason = f"任务清单不可用：{exc}"
        source = source_path(key, config)
        status = {}
        if native_probe and not reason:
            status = _benchmark_status(key, runtime["python"], source, int(time.time() / 30))
            reason = status.get("reason", "")
            if status.get("available") is False and not reason:
                reason = "运行时尚未通过依赖与资产检查"
        available = bool(runtime.get("available")) and not reason
        task_states = status.get("tasks", {})
        presets = protocol_presets() if key == "simpler" else []
        for task in entries:
            state = task_states.get(task["id"], {})
            task["available"] = available and state.get("available", True)
            task["reason"] = reason or state.get("reason", "")
            task["validation_status"] = state.get("validation_status", "dependencies_checked" if task["available"] else "unavailable")
            if "task_config_availability" in state:
                task["task_config_availability"] = state["task_config_availability"]
            if presets:
                task["protocol_presets"] = [{field: preset[field] for field in ("id", "name", "suite", "max_episode_steps")}
                                            for preset in presets if preset["native_id"] == task["native_id"]]
        backend = {"id": backend_id, "name": backend_name, "runtime_id": key,
                   "available": available, "reason": reason, "versions": versions,
                   "python": runtime.get("python"), "python_version": runtime.get("python_version"),
                   "source_path": source, "manifest_sha256": manifest_sha,
                   "runtime_version": versions.get("mujoco" if backend_id == "mujoco" else "sapien")}
        if key == "maniskill":
            backend["capabilities"] = {name: status.get(name, False) for name in
                                       ("cuda_available", "render_device_available", "gpu_physics_available")}
        suites = list(dict.fromkeys(task.get("suite", "default") for task in entries))
        return {"id": key, "name": name, "description": description,
                        "version": data.get("version") or data.get("source", {}).get("version") or versions.get(required[0], "未安装"),
                        "category": "机器人操作", "tasks": entries, "task_count": len(entries),
                        "available_task_count": sum(task["available"] for task in entries),
                        "suites": suites, "source": data.get("source", {}), "manifest_sha256": manifest_sha,
                        "excluded_tasks": data.get("excluded_tasks", []), "unsupported_scope": data.get("unsupported_scope", []),
                        "backends": [backend], "policies": [{"id": "random", "name": "随机动作 · 环境检查"}, {"id": "zero", "name": "零动作 · 环境检查"}],
                        "tags": [backend_name.split(" /")[0], f"{len(entries)} entries" if key == "simpler" else f"{len(entries)} tasks"],
                        "setup_command": f"./scripts/setup/setup_{key}.sh",
                        "validation_kind": "environment_smoke_test"}
    # Each probe owns its isolated interpreter; one slow native dependency must
    # not serialize every other benchmark's readiness check.
    with ThreadPoolExecutor(max_workers=len(ACTIVE_BENCHMARKS)) as pool:
        return list(pool.map(build_entry, ACTIVE_BENCHMARKS))


def get_catalog(config: dict) -> list[dict]:
    """Strict runtime readiness, including native renderer/asset probes."""
    return _catalog(config, native_probe=True)


def display_catalog(config: dict) -> list[dict]:
    """Static unchecked catalog; never executes a private interpreter."""
    return _catalog(config, native_probe=False)


@functools.lru_cache(maxsize=32)
def _benchmark_status(key: str, python: str, source: str, freshness: int) -> dict:
    """Run admission checks in the isolated interpreter, never in the API process."""
    if key == "libero":
        try:
            from .runners.libero import source_identity
            source_identity(source)
            return {"reason": ""}
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            return {"reason": f"LIBERO 固定源码或资产校验失败：{exc}"}
    module = {"maniskill": "maniskill", "robocasa": "robocasa", "robotwin": "robotwin", "simpler": "simpler"}[key]
    script = "from local_platform.runners import " + module + " as runner; import json,sys; print(json.dumps(runner.runtime_status(sys.executable, sys.argv[1])))"
    env = allowed_environment()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("MUJOCO_GL", "egl")
    env.setdefault("MS_ASSET_DIR", str(ROOT / ".runtimes/assets/maniskill"))
    try:
        result = subprocess.run([python, "-c", script, source], cwd=ROOT, env=env, text=True, capture_output=True, timeout=45)
        if result.returncode:
            return {"reason": "运行环境检查失败：" + (result.stderr[-1200:] or result.stdout[-1200:])}
        status = json.loads(result.stdout.strip().splitlines()[-1])
        if not isinstance(status, dict):
            raise ValueError("Invalid runtime status")
        return status
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"reason": f"运行环境检查未完成：{exc}"}


def invalidate_probe_cache() -> None:
    """Forget all readiness snapshots after an explicit user refresh.

    The time buckets normally bound probe cost. Clearing the API's catalog
    alone would reuse an old bucket after assets or runtime packages change.
    This only invalidates memory; the next catalog read performs fresh probes.
    """
    _probe_python.cache_clear()
    _benchmark_status.cache_clear()
    _gpu.cache_clear()


def build_command(spec: dict, output_dir: Path, config: dict) -> list[str]:
    benchmark = spec.get("benchmark_id", spec.get("benchmark"))
    task = spec.get("task_id", spec.get("task"))
    selected_backend = spec.get("backend_id", spec.get("backend"))
    policy = spec.get("policy_id", spec.get("policy", "random"))
    item = next((item for item in get_catalog(config) if item["id"] == benchmark), None)
    if not item or task not in {task["id"] for task in item["tasks"]}:
        raise ValueError("未知 benchmark 或任务")
    task_info = next(entry for entry in item["tasks"] if entry["id"] == task)
    if task_info.get("available") is False:
        raise ValueError(task_info.get("reason") or "任务尚未就绪")
    backend = next((entry for entry in item["backends"] if entry["id"] == selected_backend), None)
    if not backend or not backend["available"]:
        raise ValueError(backend["reason"] if backend else "该任务不支持所选物理后端")
    if policy not in {entry["id"] for entry in item["policies"]}:
        raise ValueError("该 benchmark 不支持所选策略")
    runtime = next(item for item in _inventory(config) if item["id"] == backend["runtime_id"])
    return [runtime["python"], "-u", str(ROOT / "local_platform/worker.py"), "--spec", str(output_dir / "spec.json"), "--output-dir", str(output_dir)]
