"""Immutable resource, file, native runtime and evaluation implementation bindings."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess

from fastapi import HTTPException

from ..generation.dataset import digest
from ..resource_generation.bindings import ResourceGenerationBindings
from .leases import ResourceEvaluationLeases

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "resource-evaluation-binding.v1"


def implementation_identity():
    paths = sorted(Path(__file__).parent.glob("*.py"))
    return digest({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths})


class ResourceEvaluationBindings(ResourceGenerationBindings):
    def __init__(self, composed, data_dir):
        self.composed, self.repo = composed, composed.repo
        self.leases = ResourceEvaluationLeases(composed, data_dir)

    def runtime(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        command = "import json; from local_platform.resource_evaluation.worker import runtime_identity; print(json.dumps(runtime_identity(),sort_keys=True))"
        try:
            result = subprocess.run([self.composed.python, "-c", command], cwd=ROOT, env=env,
                capture_output=True, timeout=30, check=True)
            if len(result.stdout) > 256 * 1024:
                raise ValueError("Runtime identity exceeds its bound")
            identity = json.loads(result.stdout)
            source = identity["source_runtime_identity"]
            if identity["sha256"] != digest({k: v for k, v in identity.items() if k != "sha256"}):
                raise ValueError("Runtime identity hash differs")
            return {"python": self.composed.python, "python_version": source["versions"]["python"],
                "versions": {key: source["versions"][key] for key in ("numpy", "mujoco")},
                "composed_runtime_identity": source, "evaluation_runtime_identity": identity,
                "resource_inputs_root": str(self.leases.directory), "code_sha256": implementation_identity()}
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, "固定实例模型评估运行时不可用：" + str(exc)[-800:]) from exc

    def freeze(self, refs, execution):
        value = super()._freeze(refs, execution)
        value.pop("identity_sha256")
        value.update(schema_version=SCHEMA, adapter_identity_sha256=implementation_identity(),
                     evaluation_runtime_identity=execution["evaluation_runtime_identity"])
        return {**value, "identity_sha256": digest(value)}

    def verify(self, plan):
        binding = plan["resource_binding"]
        if binding.get("identity_sha256") != digest({k: v for k, v in binding.items() if k != "identity_sha256"}):
            raise HTTPException(409, "固定实例评估绑定摘要无效")
        current = self.runtime()
        if current != plan["execution"] or self.freeze(plan["request"]["instances"], current) != binding:
            raise HTTPException(409, "模型评估输入、原生环境或实现身份变化，请重新创建计划")
        self._verify_pin("resource_evaluation_plan", plan["id"], binding)

    def pin_plan(self, plan):
        self._pin("resource_evaluation_plan", plan["id"], plan["resource_binding"])

    def pin_run(self, run):
        self._pin("resource_evaluation_run", run["id"], run["execution_binding"]["resource_binding"])

    def release(self, kind, identifier):
        with self.repo.transaction():
            self.repo.unpin("resource_evaluation_" + kind, identifier)

    @staticmethod
    def case_binding(binding, index):
        value = deepcopy(binding)
        value["instances"] = [value["instances"][index]]
        value.pop("identity_sha256")
        value["identity_sha256"] = digest(value)
        return value
