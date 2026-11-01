"""Server-qualified, immutable instances for the normal generation worker."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess

from fastapi import HTTPException

from ..generation.dataset import canonical, digest
from ..resources.models import Reference
from ..resources.service import reference
from .leases import ResourceInputLeases

ROOT = Path(__file__).resolve().parents[2]
PROVIDER = "composed_panda_push"
RECIPE_ID = "custom.composed_panda_push_v1"
SCHEMA = "resource-generation-binding.v1"


def implementation_identity():
    paths = (Path(__file__), Path(__file__).with_name("leases.py"), Path(__file__).with_name("__init__.py"))
    return digest({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths})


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


class ResourceGenerationBindings:
    def __init__(self, composed_tasks, data_dir):
        self.composed = composed_tasks
        self.repo = composed_tasks.repo
        self.leases = ResourceInputLeases(composed_tasks, data_dir)

    def recipe(self):
        recipe = {"id": RECIPE_ID, "name": "固定实例 Panda 原生推物专家", "provider": PROVIDER,
            "release": "v1", "task_id": RECIPE_ID, "benchmark_id": "custom", "backend_id": "mujoco",
            "method": "EXPERT_SCRIPT", "robot_id": "panda", "control_mode": "joint_position",
            "sampling_preset": "fixed_qualified_instances", "source_kind": "resource_instances",
            "description": "恢复已采样的固定原生初态，执行物理控制并仅发布通过任务判据的真实轨迹。",
            "available": False, "execution": {"python": self.composed.python,
                "local_execution_profile": "composed-panda-software-egl.v1",
                "resource_inputs_root": str(self.leases.directory),
                "resource_binding_code_sha256": implementation_identity()}}
        try:
            env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
            code = "import json; from local_platform.generation.composed_panda_push import runtime_identity; print(json.dumps(runtime_identity(),sort_keys=True))"
            result = subprocess.run([self.composed.python, "-c", code], cwd=ROOT, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, check=True)
            if len(result.stdout) > 256 * 1024:
                raise ValueError("Native runtime identity exceeds its limit")
            identity = json.loads(result.stdout)
            source = identity["source_runtime_identity"]
            recipe["execution"].update(provider_runtime_identity=identity, composed_runtime_identity=source,
                python_version=source["versions"]["python"],
                versions={key: source["versions"][key] for key in ("numpy", "mujoco")})
            recipe.update(available=True, validation_status="qualified_fixed_instances",
                quality={"requires_native_success": True, "requires_exact_restore": True})
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            recipe["reason"] = "固定实例原生生成运行时不可用：" + str(exc)[:400]
        recipe["identity_sha256"] = digest(recipe)
        return recipe

    def _freeze(self, refs, execution, *, check_files=True):
        if not refs or len(refs) > 16:
            raise HTTPException(422, "固定实例生成需要1至16个已采样实例")
        instances, files, seen, task_ref = [], {}, set(), None
        with self.repo.lock:
            for raw in refs:
                ref = Reference.model_validate(raw).model_dump(mode="json")
                if ref["kind"] != "instance":
                    raise HTTPException(422, "生成输入必须是固定实例版本")
                instance, task, scene, snapshot = self.composed._instance(ref)
                if task_ref is None:
                    task_ref = reference(task)
                elif task_ref != reference(task):
                    raise HTTPException(422, "一个生成计划只能消费同一固定任务版本的实例")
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
                    raise HTTPException(422, "候选实例具有重复的原生物理初态，不能重复计作新示范")
                seen.add(item["source_family_id"])
                instances.append(item)
                for file in self.composed._input_files(scene):
                    files[file["path"]] = file
            if len(files) > 1024 or sum(file["size_bytes"] for file in files.values()) > 1024**3:
                raise HTTPException(413, "生成输入超过1024文件或1 GiB")
            if check_files:
                for file in files.values():
                    with self.composed.files.open_verified(file):
                        pass
        value = {"schema_version": SCHEMA, "instances": instances,
            "files": sorted(files.values(), key=lambda item: item["path"]),
            "runtime_identity": execution["composed_runtime_identity"],
            "adapter_identity_sha256": implementation_identity()}
        if len(canonical(value)) > 3 * 1024**2:
            raise HTTPException(413, "固定实例绑定超过3 MiB")
        return {**value, "identity_sha256": digest(value)}

    def freeze(self, refs, execution):
        return self._freeze(refs, execution)

    def verify(self, plan):
        binding = plan.get("resource_binding")
        if (not binding or binding.get("schema_version") != SCHEMA
                or binding.get("identity_sha256") != digest({k: v for k, v in binding.items() if k != "identity_sha256"})):
            raise HTTPException(409, "固定实例绑定摘要无效")
        current = self.freeze(plan["request"]["resource_instances"], plan["execution"])
        if current != binding:
            raise HTTPException(409, "固定实例、文件或消费代码身份已变化，请重新创建计划")
        self._verify_pin("generation_plan", plan["id"], binding)

    def _pin(self, kind, owner, binding):
        with self.repo.transaction():
            for item in binding["instances"]:
                self.composed._instance(reference(item["instance"]))
                self.repo.db.execute("INSERT OR IGNORE INTO resource_external_references VALUES(?,?,?)",
                    (kind, owner, item["instance"]["version_id"]))

    def _verify_pin(self, kind, owner, binding):
        expected = {item["instance"]["version_id"] for item in binding["instances"]}
        with self.repo.lock:
            actual = {row[0] for row in self.repo.db.execute(
                "SELECT target_id FROM resource_external_references WHERE owner_kind=? AND owner_id=?", (kind, owner))}
        if actual != expected:
            raise HTTPException(409, "固定实例生成保护引用缺失或改变")

    def pin_plan(self, plan):
        self._pin("generation_plan", plan["id"], plan["resource_binding"])

    def pin_job(self, plan, job_id):
        self._pin("generation_job", job_id, plan["resource_binding"])

    def pin_dataset(self, plan, dataset_id):
        self._pin("generation_dataset", dataset_id, plan["resource_binding"])

    def release_plan(self, plan):
        with self.repo.transaction():
            self.repo.unpin("generation_plan", plan["id"])

    def release_dataset(self, dataset_id):
        with self.repo.transaction():
            self.repo.unpin("generation_dataset", dataset_id)

    def prepare(self, plan, job_id):
        self.verify(plan)
        self._verify_pin("generation_job", job_id, plan["resource_binding"])
        return self.leases.prepare(plan, job_id)

    @staticmethod
    def families(plan):
        return {item["source_family_id"]: plan["request"]["split"]
            for item in plan["resource_binding"]["instances"][:plan["request"]["max_candidates"]]}

    @staticmethod
    def validate_candidate(plan, report, metadata=None):
        item = plan["resource_binding"]["instances"][report["index"]]
        if report["seed"] != item["instance"]["data"]["seed"]:
            raise ValueError("Resource candidate changed its frozen instance seed")
        if metadata is not None:
            expected = {"resource_binding_identity_sha256": plan["resource_binding"]["identity_sha256"],
                "resource_instance_version_id": item["instance"]["version_id"],
                "resource_snapshot_sha256": item["snapshot"]["sha256"],
                "source_family_id": item["source_family_id"]}
            if any(metadata.get("provenance", {}).get(key) != value for key, value in expected.items()):
                raise ValueError("Resource episode lost its fixed input provenance")
            if metadata.get("task_id") != plan["recipe"]["task_id"] or metadata.get("source_family_id") != item["source_family_id"]:
                raise ValueError("Resource episode changed its task or source family")
        return item["source_family_id"]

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
        return {"items": items, "recipe_id": RECIPE_ID,
            "limits": {"max_instances": 16, "max_steps": 600}}
