"""Immutable resource, file, native runtime and evaluation implementation bindings."""
from copy import deepcopy
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import uuid

from fastapi import HTTPException

from local_platform.native.content import canonical, digest
from local_platform.worker_resources import cpu_lease, reap_process
from ..resources.models import Reference
from ..resources.service import reference
from .leases import ResourceEvaluationLeases
from .identity import implementation_identity as implementation_identity
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "resource-evaluation-binding.v1"


def source_family(item):
    """IDs, names and RNG labels cannot give the same physical input a new split."""
    scene = deepcopy(item["scene"]["data"])
    inputs = {}
    for node in item["nodes"]:
        asset = deepcopy(node["asset"]["data"])
        adaptation = deepcopy(node["adaptation"]["data"]) if node["adaptation"] else None
        if adaptation is not None:
            adaptation["asset"] = asset
        inputs[node["node_id"]] = {"asset": asset, "adaptation": adaptation}
    for node in scene["objects"]:
        node["asset"] = inputs[node["node_id"]]["asset"]
        node["adaptation"] = inputs[node["node_id"]]["adaptation"]
    snapshot = item["snapshot"]
    state = {key: snapshot[key] for key in ("spec", "state_count", "values", "baseline_observation")}
    return "resource-family-" + digest({"scene": scene, "state": state,
        "native_integrator": "implicitfast"})


class ResourceEvaluationBindings:
    def __init__(self, composed, data_dir, *, capacity, worker_active):
        self.composed, self.repo = composed, composed.repo
        self.leases = ResourceEvaluationLeases(composed, data_dir, capacity=capacity, worker_active=worker_active)

    def runtime(self, *, lease=None):
        env = allowed_environment(PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        command = "import json; from local_platform.resource_evaluation.worker import runtime_identity; print(json.dumps(runtime_identity(),sort_keys=True))"
        try:
            allocation = nullcontext(lease) if lease is not None else cpu_lease(
                self.leases.capacity, 'resource_runtime', uuid.uuid4().hex,
                cancel=self.leases.stop, pending=self.leases.pending_leases)
            with self.leases._gate(), allocation as allocated:
                if getattr(allocated, 'remote', False):
                    remote = allocated.run('runtime.resource_evaluation', {}, timeout=30)
                    output = canonical(remote.result['identity'])
                else:
                    with self.leases.owner_gate.lock:
                        if self.leases.stop.is_set():
                            raise RuntimeError('Resource runtime inspection is stopping')
                        process = SupervisedProcess([self.composed.python, "-c", command], cwd=ROOT,
                            receipt_path=self.leases.directory / ("runtime-cleanup-" + uuid.uuid4().hex + ".json"), discard_receipt=True,
                            started=lambda child: self.leases.processes.__setitem__(allocated.id, child),
                            env=allocated.child_environment(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, pass_fds=(*allocated.pass_fds, self.leases._gate_fd))
                        self.leases.processes[allocated.id] = process
                    try:
                        output, _ = process.communicate(timeout=30)
                        if process.returncode:
                            raise subprocess.CalledProcessError(process.returncode, process.args)
                    finally:
                        reap_process(process)
                        with self.leases.owner_gate.lock:
                            self.leases.processes.pop(allocated.id, None)
                allocated.assert_current()
            if len(output) > 256 * 1024:
                raise ValueError("Runtime identity exceeds its bound")
            identity = json.loads(output)
            source = identity["source_runtime_identity"]
            if identity["sha256"] != digest({k: v for k, v in identity.items() if k != "sha256"}):
                raise ValueError("Runtime identity hash differs")
            return {"python": self.composed.python, "python_version": source["versions"]["python"],
                "versions": {key: source["versions"][key] for key in ("numpy", "mujoco")},
                "composed_runtime_identity": source, "evaluation_runtime_identity": identity,
                "resource_inputs_root": str(self.leases.directory), "code_sha256": implementation_identity()}
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, "固定实例模型评估运行时不可用：" + str(exc)[-800:]) from exc

    def verify(self, plan, *, lease=None, execution=None):
        binding = plan["resource_binding"]
        if binding.get("identity_sha256") != digest({k: v for k, v in binding.items() if k != "identity_sha256"}):
            raise HTTPException(409, "固定实例评估绑定摘要无效")
        current = self.runtime(lease=lease) if execution is None else execution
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

    def freeze(self, refs, execution):
        if not refs or len(refs) > 16:
            raise HTTPException(422, "固定实例评测需要1至16个已采样实例")
        instances, files, seen, task_ref = [], {}, set(), None
        with self.repo.lock:
            for raw in refs:
                ref = Reference.model_validate(raw).model_dump(mode="json")
                if ref["kind"] != "instance":
                    raise HTTPException(422, "评测输入必须是固定实例版本")
                instance, task, scene, snapshot = self.composed._instance(ref)
                if task_ref is None:
                    task_ref = reference(task)
                elif task_ref != reference(task):
                    raise HTTPException(422, "一个评测计划只能消费同一固定任务版本的实例")
                runtime = execution.get("composed_runtime_identity")
                if not runtime or snapshot["runtime_identity_sha256"] != runtime.get("sha256"):
                    raise HTTPException(409, "实例采样运行身份与当前原生运行时不同，请重新采样")
                nodes = []
                for component in self.composed._components(scene):
                    source = component.pop("source")
                    prefix = self.composed._prefix(source)
                    entrypoint = source["data"]["entrypoint"]
                    nodes.append({**component, "entrypoint": prefix + entrypoint if entrypoint else None})
                item = {"instance": instance, "task": task, "scene": scene,
                    "nodes": nodes, "snapshot": snapshot}
                item["source_family_id"] = source_family(item)
                if item["source_family_id"] in seen:
                    raise HTTPException(422, "评测实例具有重复的原生物理初态，不能重复计作独立案例")
                seen.add(item["source_family_id"])
                instances.append(item)
                for file in self.composed._input_files(scene):
                    files[file["path"]] = file
            if len(files) > 1024 or sum(file["size_bytes"] for file in files.values()) > 1024**3:
                raise HTTPException(413, "评测输入超过1024文件或1 GiB")
            for file in files.values():
                with self.composed.files.open_verified(file):
                    pass
        value = {"schema_version": SCHEMA, "instances": instances,
            "files": sorted(files.values(), key=lambda item: item["path"]),
            "runtime_identity": execution["composed_runtime_identity"],
            "adapter_identity_sha256": implementation_identity(),
            "evaluation_runtime_identity": execution["evaluation_runtime_identity"]}
        if len(canonical(value)) > 3 * 1024**2:
            raise HTTPException(413, "固定实例绑定超过3 MiB")
        return {**value, "identity_sha256": digest(value)}

    def _pin(self, kind, owner, binding):
        with self.repo.transaction():
            for item in binding["instances"]:
                self.composed._instance(reference(item["instance"]))
                self.repo.db.execute("INSERT INTO resource_external_references VALUES(?,?,?) ON CONFLICT DO NOTHING",
                    (kind, owner, item["instance"]["version_id"]))

    def _verify_pin(self, kind, owner, binding):
        expected = {item["instance"]["version_id"] for item in binding["instances"]}
        with self.repo.lock:
            actual = {row[0] for row in self.repo.db.execute(
                "SELECT target_id FROM resource_external_references WHERE owner_kind=? AND owner_id=?", (kind, owner))}
        if actual != expected:
            raise HTTPException(409, "固定实例评测保护引用缺失或改变")

    def eligible_instances(self, task_ref=None):
        items = []
        with self.repo.lock:
            rows = self.repo.db.execute("SELECT v.document FROM composed_task_instances q JOIN versions v ON v.id=q.version_id ORDER BY v.rowid DESC LIMIT 256").fetchall()
            for row in rows:
                record = json.loads(row[0])
                try:
                    instance, task, _, snapshot = self.composed._instance(reference(record))
                except HTTPException:
                    continue
                if task_ref is not None and reference(task) != task_ref:
                    continue
                items.append({"instance": reference(instance), "name": instance["name"],
                    "task": reference(task), "task_name": task["name"],
                    "max_steps": task["data"]["max_steps"],
                    "seed_text": str(instance["data"]["seed"]), "snapshot_sha256": snapshot["sha256"]})
        return {"items": items,
            "limits": {"max_instances": 16, "max_steps": 600}}
