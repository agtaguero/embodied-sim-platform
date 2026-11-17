"""Freeze and verify environment bindings without changing identity inputs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
from fastapi import HTTPException
from .codec import encode
from .constants import ROOT


def result_packages(spec: dict) -> tuple[str, ...]:
    if spec["benchmark_id"] == "physics-lab":
        return ("mujoco",) if spec["backend_id"] == "mujoco" else ("isaacsim",)
    return {
        "classic-control": ("gymnasium",),
        "mujoco": ("gymnasium", "mujoco"),
        "robosuite": ("robosuite", "mujoco"),
        "maniskill": ("mani-skill", "sapien", "torch", "gymnasium"),
        "libero": ("libero", "mujoco"),
        "robocasa": ("robocasa", "robosuite", "mujoco"),
        "robotwin": ("sapien", "torch", "mplib", "nvidia-curobo"),
        "simpler": ("sapien", "gymnasium"),
        "isaaclab": ("isaacsim", "isaaclab", "isaaclab-tasks", "isaaclab-newton", "isaaclab-physx", "newton", "warp-lang"),
    }[spec["benchmark_id"]]


def freeze_execution_binding(spec: dict, backend: dict) -> dict:
    """Keep the venv pathname: resolving its symlink would select system Python."""
    executable = backend.get("python")
    versions = backend.get("versions")
    if not executable or not Path(executable).is_absolute() or not os.access(executable, os.X_OK):
        raise HTTPException(409, "选定运行时没有可执行的 Python 绝对路径")
    if not backend.get("runtime_id") or not backend.get("python_version") or not isinstance(versions, dict):
        raise HTTPException(409, "选定运行时缺少身份或版本信息，请刷新环境检测")
    if any(not isinstance(version, str) or not version for version in versions.values()):
        raise HTTPException(409, "运行时包版本信息无效")
    if any(not versions.get(package) for package in result_packages(spec)):
        raise HTTPException(409, "选定运行时缺少任务所需的精确包版本")
    return {
        "runtime_id": backend["runtime_id"], "python": executable,
        "python_version": backend["python_version"], "versions": dict(versions),
        **({"source_path": backend["source_path"]} if backend.get("source_path") else {}),
        **({"task_manifest_sha256": backend["manifest_sha256"]} if backend.get("manifest_sha256") else {}),
    }


def integration_runner_sources() -> list[str]:
    """The run worker, every runner/adapter it selects by benchmark id, and their import closure.

    ``benchmarks/rpc.py`` runs in the control plane but sets the worker's RPC overlay path.
    """
    from local_platform.native.source_identity import with_execution_dependencies
    from local_platform.runners import NATIVE_RUNNERS
    from local_platform.model_evaluation.runner import ADAPTER_CLASSES
    names = ["local_platform/worker.py", "local_platform/benchmarks/rpc.py",
             "local_platform/native/supervised_process.py"]
    names += ["local_platform/runners/" + name + ".py" for name in NATIVE_RUNNERS]
    names += ["local_platform/benchmarks/" + name + ".py" for name in ADAPTER_CLASSES]
    return with_execution_dependencies(ROOT, names)


def integration_runner_identity() -> str:
    """Freeze the local observation/control bridge alongside the native runtime."""
    return hashlib.sha256(encode({name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                                  for name in integration_runner_sources()}).encode()).hexdigest()


def verify_execution_binding(binding: dict, expected_versions: dict, env: dict) -> None:
    """Inspect metadata in the frozen interpreter; never select another runtime."""
    if binding.get("integration_runner_sha256") and binding["integration_runner_sha256"] != integration_runner_identity():
        raise RuntimeError("冻结的环境适配代码已改变，请重新创建评测计划")
    script = """import importlib.metadata as m,json,sys
versions={}
for package in json.loads(sys.argv[1]):
 try: versions[package]=m.version(package)
 except m.PackageNotFoundError: versions[package]=None
print(json.dumps({'python':sys.executable,'python_version':sys.version.split()[0],'versions':versions}))
"""
    try:
        checked = subprocess.run(
            [binding["python"], "-c", script, encode(list(expected_versions))],
            capture_output=True, text=True, timeout=15, env=env, cwd=ROOT,
        )
        if checked.returncode:
            raise RuntimeError(checked.stderr[-500:] or f"exit {checked.returncode}")
        actual = json.loads(checked.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"冻结运行时无法核验：{exc}") from exc
    if actual.get("python") != binding["python"] or actual.get("python_version") != binding["python_version"]:
        raise RuntimeError("冻结的 Python 解释器或版本已改变，请新建运行")
    if actual.get("versions") != expected_versions:
        raise RuntimeError("冻结的运行时包版本已改变或缺失，请新建运行")
