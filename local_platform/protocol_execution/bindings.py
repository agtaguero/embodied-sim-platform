"""Bounded admission in the control process; native imports stay in the worker."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess

from fastapi import HTTPException

from ..evaluation_protocols import digest, get_protocol
from ..evaluation_protocols.catalog import inspect_sources, MAX_SOURCE_BYTES
from ..integration import make_evaluation_protocol, resolve_binding, verify_binding
from ..model_control import digest as policy_digest
from .. import runtimes
from .contract import PROFILE, BENCHMARK_PROFILE, SUPPORTED_PROTOCOLS, configuration_conditions, execution_conditions

ROOT = Path(__file__).resolve().parents[2]
SUPPORTED_PROTOCOL = PROFILE


def implementation_identity():
    return digest({path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in sorted(Path(__file__).parent.glob("*.py"))})


class ProtocolExecutionBindings:
    def __init__(self, manager):
        self.manager = manager

    def runtime(self):
        config = self.manager.config()
        catalog, _ = self.manager.inspect()
        benchmark = next((item for item in catalog if item["id"] == "libero"), None)
        backend = next(iter((benchmark or {}).get("backends", [])), {})
        if not backend.get("available"):
            raise HTTPException(409, backend.get("reason") or "LIBERO 原生环境未就绪")
        source = runtimes.source_path("libero", config)
        script = ("import json,sys; from local_platform.protocol_execution.worker import runtime_identity; "
                  "print(json.dumps(runtime_identity(sys.argv[1]), sort_keys=True))")
        env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        try:
            process = subprocess.run([backend["python"], "-c", script, source], cwd=ROOT, env=env,
                                     capture_output=True, timeout=90, check=True)
            if len(process.stdout) > 2 * 1024**2:
                raise ValueError("Runtime identity exceeds its bound")
            identity = json.loads(process.stdout)
            if identity.get("sha256") != digest({k: v for k, v in identity.items() if k != "sha256"}):
                raise ValueError("Runtime identity digest differs")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, "LIBERO 协议执行环境不可用：" + str(exc)[-800:]) from exc
        return {"python": backend["python"], "source_path": source, "runtime_identity": identity,
                "python_version": backend.get("python_version"), "versions": backend.get("versions", {}),
                "task_availability": {item["id"]: {key: item.get(key) for key in ("available", "reason")}
                                      for item in benchmark["tasks"]}}

    @staticmethod
    def source_reasons(record, runtime):
        saved = record["plan"]["protocol"]
        protocol = get_protocol(saved["id"], expected_sha256=saved["sha256"])
        roots = {"libero": runtime["source_path"], "platform": ROOT}
        report = inspect_sources(saved["id"], {source["id"]: roots[source["id"]] for source in protocol["sources"]},
            expected_sha256=saved["sha256"])
        return ["固定来源文件校验失败：" + item["path"] + " (" + item["status"] + ")"
                for item in report["files"] if item["status"] != "matched"]

    @staticmethod
    def configuration_reasons(configuration, runtime, profile_id=PROFILE):
        reasons = []
        expected = configuration_conditions(profile_id)
        for key, value in expected.items():
            if configuration.get(key) != value:
                reasons.append(f"当前执行器不支持保存条件 {key}={configuration.get(key)!r}")
        state = runtime["task_availability"].get(configuration["task_id"])
        if not state or not state.get("available"):
            reasons.append((state or {}).get("reason") or "所选案例任务未通过当前环境资格检查")
        root = Path(runtime["source_path"]).resolve()
        for name in ("task_definition", "initial_states"):
            item = configuration[name]
            path = (root / item["path"]).resolve()
            try:
                if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > MAX_SOURCE_BYTES:
                    raise ValueError("file missing, outside source, or too large")
                raw = path.read_bytes()
                if len(raw) > MAX_SOURCE_BYTES or hashlib.sha256(raw).hexdigest() != item["sha256"]:
                    raise ValueError("SHA256 differs")
            except (OSError, ValueError) as exc:
                reasons.append(f"保存的 {name} 不可用：{item['path']} ({exc})")
        return reasons

    @staticmethod
    def policy(model, fixed_model, configuration, case, profile_id=PROFILE, reference_seed=None):
        conditions = execution_conditions(case, configuration, profile_id, reference_seed)
        task = {"id": configuration["task_id"], "benchmark_id": "libero",
                "suite": configuration["groups"]["suite"]}
        options = {"benchmark_id": "libero", "episodes": 1, "seed": conditions["seed_binding"]["policy_seed"],
                   "max_steps": configuration["max_steps"], "init_state_index": case["scenario"]["init_state_index"],
                   "robot_id": configuration["robot_id"], "control_mode": configuration["controller"]}
        integration = resolve_binding(model, task, options)
        verify_binding(integration, require_current=True)
        protocol = make_evaluation_protocol(model, task, options, binding=integration)
        # Freeze the separately versioned execution rules after the established
        # single-case model binding is built. Do not change legacy adapter defaults.
        protocol.update(warmup_steps=configuration["warmup_steps"],
                        warmup_action=deepcopy(configuration["warmup_action"]),
                        protocol_execution=conditions)
        if profile_id == BENCHMARK_PROFILE:
            protocol.update(native_camera_size=128, policy_lifecycle="task_session")
        return dict(deepcopy(fixed_model), protocol=protocol, protocol_sha256=policy_digest(protocol),
                    integration_plan=integration)
