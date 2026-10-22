"""Local runtime inventory; never import a simulator into the API process."""
from __future__ import annotations

import functools
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from .runners.libero import TASKS as LIBERO_TASKS
from .runners.isaaclab import TASKS as ISAACLAB_TASKS

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("numpy", "gymnasium", "mujoco", "robosuite", "libero", "bddl", "gym", "mani-skill", "sapien", "isaacsim", "newton", "warp-lang", "torch", "isaaclab", "isaaclab-tasks", "isaaclab-newton", "isaaclab-physx", "grpcio", "protobuf")
TASKS = {
    "classic-control": [("CartPole-v1", "CartPole"), ("Pendulum-v1", "Pendulum"), ("MountainCarContinuous-v0", "Mountain Car Continuous")],
    "mujoco": [("HalfCheetah-v5", "Half Cheetah"), ("Ant-v5", "Ant"), ("Hopper-v5", "Hopper"), ("Walker2d-v5", "Walker 2D"), ("Reacher-v5", "Reacher"), ("InvertedPendulum-v5", "Inverted Pendulum")],
    "robosuite": [("Lift", "Panda · Lift"), ("Stack", "Panda · Stack"), ("Door", "Panda · Door"), ("NutAssembly", "Panda · Nut Assembly")],
    "physics-lab": [("cube-drop", "Cube drop · gravity & contact")],
    "libero": LIBERO_TASKS,
    "maniskill": [("PickCube-v1", "Pick Cube"), ("PushCube-v1", "Push Cube")],
    "isaaclab": ISAACLAB_TASKS,
}


def _paths(config: dict) -> dict[str, str]:
    home = Path.home()
    conda = home / "miniconda3/envs"
    defaults = {
        "local": str(ROOT / ".venv/bin/python"),
        "cpu-private": str(ROOT / ".runtimes/cpu/bin/python"),
        "robosuite-private": str(ROOT / ".runtimes/robosuite/bin/python"),
        "mujoco": str(conda / "alpha-seed-mujoco/bin/python"),
        "robosuite": str(conda / "robocasa/bin/python"),
        "isaacsim-6.2": str(ROOT / ".runtimes/isaacsim-6.2/bin/python"),
        "isaaclab": str(ROOT / ".runtimes/isaaclab/bin/python"),
        "isaacsim-existing": str(conda / "alpha-seed-isaacsim/bin/python"),
        "libero": str(ROOT / ".runtimes/libero/bin/python"),
        "maniskill": str(ROOT / ".runtimes/maniskill/bin/python"),
    }
    # This is local administrator configuration, never copied from a run request.
    for key, value in config.get("runtimes", {}).items():
        defaults[key] = str(value.get("python", "")) if isinstance(value, dict) else str(value)
    defaults.setdefault("current", sys.executable)
    return defaults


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
        result = subprocess.run([path, "-c", script], capture_output=True, text=True, timeout=10)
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
        result = subprocess.run([executable, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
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


def _select(inventory: list[dict], required: tuple[str, ...], preferred: tuple[str, ...]) -> dict | None:
    ordered = sorted(inventory, key=lambda item: preferred.index(item["id"]) if item["id"] in preferred else len(preferred))
    return next((item for item in ordered if item["available"] and all(name in item["packages"] for name in required)), None)


@functools.lru_cache(maxsize=16)
def _source_reason(benchmark: str, freshness: int) -> str:
    """Validate pinned assets with stdlib only; workers repeat this at startup."""
    try:
        if benchmark == "libero":
            from .runners.libero import source_identity
        elif benchmark == "isaaclab":
            from .runners.isaaclab import source_identity
        else:
            raise ValueError("Unknown source bundle")
        source_identity()
        return ""
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        return f"固定源码或资产校验失败：{str(exc)[:350]}"


def get_catalog(config: dict) -> list[dict]:
    inventory = _inventory(config)
    gym = _select(inventory, ("gymnasium", "numpy"), ("local", "cpu-private", "mujoco"))
    mj = _select(inventory, ("gymnasium", "mujoco"), ("local", "cpu-private", "mujoco"))
    raw_mj = _select(inventory, ("mujoco", "numpy"), ("local", "cpu-private", "mujoco"))
    robo = _select(inventory, ("robosuite", "mujoco"), ("robosuite-private", "robosuite"))
    libero = _select(inventory, ("libero", "robosuite", "mujoco"), ("libero",))
    libero_reason = "" if (ROOT / ".runtimes/libero-source/libero/libero/init_files").is_dir() else "需要安装固定 LIBERO 源码与初态资产：scripts/setup_libero.sh"
    if libero and (libero["packages"].get("robosuite") != "1.4.0" or libero["packages"].get("mujoco") != "2.3.7"):
        libero_reason = "LIBERO 需要独立的 robosuite 1.4.0 / MuJoCo 2.3.7 运行时"
    if libero and not libero_reason:
        libero_reason = _source_reason("libero", int(time.time() / 15))
    mani = _select(inventory, ("mani-skill", "sapien", "torch", "gymnasium"), ("maniskill",))
    isaacs = [item for item in inventory if item["packages"].get("isaacsim", "").startswith("6.2.")]
    isaac = next(iter(isaacs), None)
    lab = next((item for item in inventory if item["id"] == "isaaclab" and item["available"]), None)
    lab_reason = ""
    if lab and any(lab["packages"].get(name) != version for name, version in
                   {"isaacsim": "6.2.0.0", "newton": "1.6.1", "warp-lang": "1.17.0",
                    "isaaclab": "27.2.0", "isaaclab-tasks": "25.1.0"}.items()):
        lab_reason = "需要固定的 Isaac Lab / Sim 6.2 / Newton 1.6.1 / Warp 1.17 组合"
    if not (ROOT / ".runtimes/isaaclab-source/source/isaaclab").is_dir() or not (ROOT / ".runtimes/isaaclab-assets").is_dir():
        lab_reason = "需要安装固定 Isaac Lab 源码与官方资产：scripts/setup_isaaclab.sh"
    if lab and not all(lab["packages"].get(name) for name in ("isaaclab-newton", "isaaclab-physx")):
        lab_reason = "Isaac Lab 物理后端插件缺失，请修复隔离运行时"
    if lab and not lab_reason:
        lab_reason = _source_reason("isaaclab", int(time.time() / 15))
    gpu = _gpu(int(time.time() / 15))

    def backend(key: str, name: str, runtime: dict | None, reason: str = "", needs_gpu: bool = False, expected_runtime: str = "local") -> dict:
        available = bool(runtime) and not reason
        if needs_gpu and not gpu["available"]:
            available = False
            reason = (reason + "；" if reason else "") + "GPU 访问不可用：" + gpu["reason"]
        return {"id": key, "name": name, "runtime_id": runtime["id"] if runtime else expected_runtime, "available": available,
                "reason": reason or ("" if runtime else "需要安装相应的隔离运行时"),
                "versions": runtime["packages"] if runtime else {},
                "runtime_version": runtime["packages"].get("isaacsim" if key in ("physx", "newton") else "gymnasium" if key == "cpu" else "mujoco" if key == "mujoco" else "sapien") if runtime else None,
                "python": runtime["python"] if runtime else None,
                "python_version": runtime.get("python_version") if runtime else None}

    existing_isaac = next((item["packages"]["isaacsim"] for item in inventory if "isaacsim" in item["packages"]), None)
    isaac_reason = "" if isaac else (f"需要 Isaac Sim 6.2；检测到 {existing_isaac}" if existing_isaac else "需要安装 Isaac Sim 6.2")
    definitions = [
        ("classic-control", "Classic Control", "Gymnasium 经典控制任务；真实状态推进和回合记录。", "control", [backend("cpu", "CPU", gym)], gym, ["CPU", "Gymnasium"]),
        ("mujoco", "MuJoCo Locomotion", "Gymnasium 原生 MuJoCo 任务，随机或零动作环境验收。", "locomotion", [backend("mujoco", "MuJoCo", mj)], mj, ["MuJoCo", "CPU"]),
        ("robosuite", "robosuite", "Panda 机械臂操作任务；使用原生任务成功判定，不加载评测模型。", "manipulation", [backend("mujoco", "MuJoCo", robo, expected_runtime="robosuite-private")], robo, ["Panda", "Manipulation"]),
        ("physics-lab", "Physics Lab · Isaac Sim 6.2", "同一米制落体与接触验收场景，显式选择 MuJoCo、PhysX 或 Newton。非机器人策略基准。", "physics", [backend("mujoco", "MuJoCo", raw_mj), backend("physx", "Isaac Sim 6.2 / PhysX", isaac, isaac_reason, True, "isaacsim-6.2"), backend("newton", "Isaac Sim 6.2 / Newton", isaac, isaac_reason, True, "isaacsim-6.2")], isaac or raw_mj, ["Multi-backend", "Isaac Sim 6.2"]),
        ("libero", "LIBERO", "原生 LIBERO-10 的 10 个任务；固定初态与 5 步预热，支持真实相机录像。", "manipulation", [backend("mujoco", "MuJoCo / LIBERO", libero, libero_reason, expected_runtime="libero")], libero, ["LIBERO-10", "Fixed init", "Panda"]),
        ("maniskill", "ManiSkill", "Panda 原生 PickCube / PushCube；SAPIEN PhysX CPU 物理，支持原生 GPU 画面预览与录像。", "manipulation", [backend("sapien", "SAPIEN / PhysX CPU", mani, expected_runtime="maniskill")], mani, ["SAPIEN", "Panda", "CPU"]),
        ("isaaclab", "Isaac Lab · Sim 6.2", "固定上游版本的原生 Cartpole；独立环境，分别选择 PhysX 或 Newton，支持原生相机录像。", "control", [backend("physx", "Isaac Lab / PhysX", lab, lab_reason, True, "isaaclab"), backend("newton", "Isaac Lab / Newton", lab, lab_reason, True, "isaaclab")], lab, ["Isaac Sim 6.2", "Native Cartpole", "GPU"]),
    ]
    catalog = []
    for key, name, description, category, backends, runtime, tags in definitions:
        policies = [{"id": "random", "name": "Seeded random · 环境验收"}, {"id": "zero", "name": "Zero action · 环境验收"}]
        if key == "classic-control":
            policies.append({"id": "controller", "name": "Handcrafted controller · 环境验收"})
        if key == "physics-lab":
            policies = [{"id": "passive", "name": "Passive gravity · 物理验收"}]
        versions = runtime["packages"] if runtime else {}
        package = {"classic-control": "gymnasium", "mujoco": "mujoco", "robosuite": "robosuite", "physics-lab": "isaacsim", "libero": "libero", "maniskill": "mani-skill", "isaaclab": "isaaclab"}[key]
        catalog.append({"id": key, "name": name, "description": description, "version": "cube-drop.v1" if key == "physics-lab" else versions.get(package, "not installed"),
                        "category": category, "tasks": [{"id": task, "name": title} for task, title in TASKS[key]],
                        "backends": backends, "policies": policies, "tags": tags, "validation_kind": "environment_smoke_test"})
    return catalog


def build_command(spec: dict, output_dir: Path, config: dict) -> list[str]:
    benchmark = spec.get("benchmark_id", spec.get("benchmark"))
    task = spec.get("task_id", spec.get("task"))
    selected_backend = spec.get("backend_id", spec.get("backend"))
    policy = spec.get("policy_id", spec.get("policy", "random"))
    item = next((item for item in get_catalog(config) if item["id"] == benchmark), None)
    if not item or task not in {task["id"] for task in item["tasks"]}:
        raise ValueError("未知 benchmark 或任务")
    backend = next((entry for entry in item["backends"] if entry["id"] == selected_backend), None)
    if not backend or not backend["available"]:
        raise ValueError(backend["reason"] if backend else "该任务不支持所选物理后端")
    if policy not in {entry["id"] for entry in item["policies"]}:
        raise ValueError("该 benchmark 不支持所选策略")
    runtime = next(item for item in _inventory(config) if item["id"] == backend["runtime_id"])
    return [runtime["python"], "-u", str(ROOT / "local_platform/worker.py"), "--spec", str(output_dir / "spec.json"), "--output-dir", str(output_dir)]
