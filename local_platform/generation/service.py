"""Durable local generation jobs and independent dataset publication."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid

from fastapi import HTTPException

from .dataset import (MAX_BYTES, atomic_json, canonical, digest, export_dataset, file_digest,
                      iter_episodes, publish_dataset, read_episode, read_json, read_manifest,
                      safe_path, source_fingerprint, write_episode)
from .models import GenerationRequest
from .exports import DatasetExportMixin
from .lifecycle import DatasetLifecycleMixin
from .catalog_snapshot import CatalogSnapshot
from .worker import ROOT, code_identity

TERMINAL = {"succeeded", "partial", "failed", "cancelled", "interrupted"}
WORKER_SCRIPT = Path(__file__).with_name("worker.py")
NATIVE_DATASET_PORTS = {"robotwin_native_port_mujoco": "mujoco",
                       "robotwin_native_port_isaacsim": "isaacsim"}


def _official_mimicgen_lineage(recipe):
    if recipe.get("method") != "DEMO_AUGMENT" or recipe.get("source_kind") != "official":
        return None
    if recipe.get("provider") == "robocasa_mimicgen":
        from . import robocasa_mimicgen_lineage
        return robocasa_mimicgen_lineage
    if recipe.get("provider") == "robocasa_mimicgen_drawers":
        from . import robocasa_mimicgen_drawers_lineage
        return robocasa_mimicgen_drawers_lineage
    from .catalog import MIMICGEN_TASK_PROVIDERS, MIMICGEN_DYNAMIC_DOOR_PROVIDERS, MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS
    if recipe.get("provider") in MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS:
        from . import robocasa_mimicgen_open_multi_door_lineage
        return robocasa_mimicgen_open_multi_door_lineage
    if recipe.get("provider") in MIMICGEN_DYNAMIC_DOOR_PROVIDERS:
        from . import robocasa_mimicgen_multi_door_lineage
        return robocasa_mimicgen_multi_door_lineage
    if recipe.get("provider") in MIMICGEN_TASK_PROVIDERS:
        from . import robocasa_mimicgen_tasks_lineage
        return robocasa_mimicgen_tasks_lineage
    return None


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(prefix):
    return prefix + "-" + uuid.uuid4().hex[:20]


def _portable_source_reasons(recipe, metadata, arrays):
    """Check the retargeter's input contract before reserving native compute."""
    reasons = []
    if metadata["profile"].get("robot_id") != recipe["robot_id"]:
        reasons.append("源示范 profile.robot_id 与 Portable 配方不一致")
    if metadata["quality"].get("native_success") is not True:
        reasons.append("源示范 quality.native_success 必须明确为 true；导入成功声明仍不代表本机重放验收")

    def finite_number(value):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(value)
        except OverflowError:
            return False

    scene = metadata["provenance"].get("scene")
    if not isinstance(scene, dict):
        reasons.append("源示范缺少 provenance.scene 对象参考场景")
    else:
        position = scene.get("cube_position_m")
        if not isinstance(position, list) or len(position) != 3 or not all(finite_number(value) for value in position):
            reasons.append("源示范 provenance.scene.cube_position_m 必须是 3 个有限实数")
        if not finite_number(scene.get("reference_yaw_rad")):
            reasons.append("源示范 provenance.scene.reference_yaw_rad 必须是有限实数")
    steps = metadata["T"]
    shapes = {"command__ee_target_world_m": (steps, 3), "state__tcp_position_m": (steps + 1, 3),
              "state__cube_position_m": (steps + 1, 3), "obs__joint_position_rad": (steps + 1, 7)}
    for name, expected in shapes.items():
        if name not in arrays or arrays[name].shape != expected:
            reasons.append(f"源示范 {name} 形状必须为 {expected}")
    return reasons


class GenerationService(DatasetExportMixin, DatasetLifecycleMixin):
    def __init__(self, manager, recipe_catalog, *, recipe_resolver=None):
        self.manager, self.recipe_catalog = manager, recipe_catalog
        self.recipe_resolver = recipe_resolver
        self._catalog_snapshot = CatalogSnapshot(self.catalog)
        self.root = Path(manager.directory) / "generation"
        self.datasets = Path(manager.directory) / "datasets"
        for folder in (self.root / "plans", self.root / "jobs", self.root / "keys", self.datasets):
            folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.processes = {}
        self.log_cursors = {}
        self.thread = None
        self.threads = []
        self.executing = set()
        self.capacity_leases = {}
        self.resource_bindings = None
        self.dataset_assets = None

    def catalog(self):
        value = self.recipe_catalog()
        return {"items": value} if isinstance(value, list) else value

    def catalog_snapshot(self, *, refresh=False):
        return self._catalog_snapshot.read(refresh=refresh)

    def _current_recipe(self, recipe_id):
        # Plans/submissions always resolve freshly; presentation snapshots must
        # never authorize execution. Custom catalogs retain the original path.
        if recipe_id == "custom.composed_panda_push_v1" and self.resource_bindings is not None:
            return self.resource_bindings.recipe()
        if self.recipe_resolver is not None:
            return self.recipe_resolver(recipe_id)
        return next((item for item in self.catalog()["items"] if item["id"] == recipe_id), None)

    def start(self):
        with self.lock:
            if self.thread is not None:
                return
            for job in self.list_jobs()["items"]:
                if job["status"] not in TERMINAL:
                    published = self.datasets / ("dataset-" + job["id"])
                    if (published / "manifest.json").exists():
                        manifest = read_manifest(published)
                        for _ in iter_episodes(published):
                            pass
                        if manifest.get("generation_id") != job["id"]:
                            raise ValueError("Published dataset belongs to another generation")
                        self._update(job["id"], status="succeeded" if manifest["status"] == "READY" else "partial" if manifest["accepted_episodes"] else "failed",
                                     dataset_id=manifest["id"], accepted_episodes=manifest["accepted_episodes"],
                                     finished_at=now(), stopped_reason="recovered_atomic_publication")
                        plan = self.plan(job["plan_id"])
                        if plan.get("resource_binding") and self.resource_bindings is not None:
                            self.resource_bindings.pin_dataset(plan, manifest["id"])
                        self._link_dataset(manifest)
                        continue
                    # A restart never repeats a candidate implicitly.
                    self._update(job["id"], status="interrupted", finished_at=now(),
                                 error="控制服务重启，候选边界已保留；请显式重试。")
                elif job.get("dataset_id") and (job.get("data_asset_registration_error") or not job.get("data_asset_binding")):
                    try:
                        manifest = read_manifest(self.dataset_directory(job["dataset_id"]))
                        self._link_dataset(manifest)
                    except (HTTPException, OSError, ValueError):
                        # Deleted or corrupt bytes remain unavailable; startup
                        # must neither recreate them nor change old job results.
                        pass
            self.stop.clear()
            self.queue = queue.Queue()
            self.threads = [threading.Thread(target=self._dispatch, daemon=True,
                            name=f"generation-dispatch-{index}") for index in range(2)]
            self.thread = self.threads[0]
            for thread in self.threads:
                thread.start()

    def _link_dataset(self, manifest):
        """Recoverable metadata registration never repeats native generation."""
        if self.dataset_assets is None or not manifest.get("accepted_episodes"):
            return
        try:
            binding = self.dataset_assets.ensure_published(manifest)
            changes = {"data_asset_binding": binding, "data_asset_registration_error": None}
        except Exception as exc:
            changes = {"data_asset_registration_error": str(exc)[:1200]}
        job_id = manifest.get("generation_id")
        if job_id and self._resource("jobs", job_id).is_file():
            self._update(job_id, **changes)

    def close(self):
        self._catalog_snapshot.close()
        self.stop.set()
        for _ in self.threads:
            self.queue.put(None)
        with self.lock:
            processes = list(self.processes.values())
        for process in processes:
            self.manager.terminate(process)
        for thread in self.threads:
            thread.join(timeout=15)
        if any(thread.is_alive() for thread in self.threads):
            raise RuntimeError("生成执行线程仍在收尾，保持容量与输入所有权，不能重新启动")
        with self.lock:
            for job in self.list_jobs()["items"]:
                if job["status"] not in TERMINAL:
                    self._update(job["id"], status="interrupted", finished_at=now(), error="控制服务已停止。")
            self.thread = None
            self.threads = []

    def _resource(self, kind, resource_id):
        if not isinstance(resource_id, str) or not resource_id or Path(resource_id).name != resource_id or resource_id in {".", ".."}:
            raise HTTPException(404, "资源不存在")
        return safe_path(self.root / kind, resource_id + ".json")

    def _job_dir(self, job_id):
        self._resource("jobs", job_id)
        return safe_path(self.root / "outputs", job_id)

    def _load(self, kind, resource_id):
        path = self._resource(kind, resource_id)
        if not path.is_file():
            raise HTTPException(404, "资源不存在")
        return read_json(path)

    def plan(self, plan_id):
        return self._load("plans", plan_id)

    def archive_plan(self, plan_id):
        with self.lock:
            plan = self.plan(plan_id)
            if not plan.get("resource_binding") or self.resource_bindings is None:
                raise HTTPException(422, "仅固定资源生成计划支持释放资源保护引用")
            if any(job["plan_id"] == plan_id and (job["status"] not in TERMINAL or job["id"] in self.processes)
                   for job in self.list_jobs()["items"]):
                raise HTTPException(409, "生成计划仍有活动作业，暂不能归档")
            path = self.root / "archived-plans.json"
            archived = read_json(path) if path.exists() else {}
            archived.setdefault(plan_id, now())
            # Disable submissions durably before releasing resource protection.
            atomic_json(path, archived)
            self.resource_bindings.release_plan(plan)
            return {"plan_id": plan_id, "archived": True,
                    "preserved": "计划审计记录、作业与数据集的独立资源保护引用"}

    def job(self, job_id):
        return self._load("jobs", job_id)

    def list_jobs(self):
        with self.lock:
            values = [read_json(path) for path in (self.root / "jobs").glob("*.json")]
        return {"items": sorted(values, key=lambda v: v["created_at"], reverse=True)}

    def _update(self, job_id, **changes):
        with self.lock:
            value = self.job(job_id)
            value.update(changes)
            atomic_json(self._resource("jobs", job_id), value)
            return value

    def _idempotent(self, operation, key, request):
        if key is None:
            return None
        if not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        path = self.root / "keys" / (hashlib.sha256((operation + ":" + key).encode()).hexdigest() + ".json")
        if path.exists():
            value = read_json(path)
            if value["request_sha256"] != digest(request):
                raise HTTPException(409, "同一幂等键不能用于不同请求")
            return value
        return {"path": str(path), "request_sha256": digest(request)}

    def create_plan(self, request, key=None):
        request = GenerationRequest.model_validate(request).model_dump()
        if request["max_candidates"] < request["target_episodes"]:
            raise HTTPException(422, "候选预算不能少于目标回合数")
        with self.lock:
            previous = self._idempotent("plan", key, request)
            if previous and previous.get("id"):
                return self.plan(previous["id"])
            recipe = self._current_recipe(request["recipe_id"])
            if recipe is None:
                raise HTTPException(404, "生成配方不存在")
            recipe = json.loads(canonical(recipe))
            resource_provider = recipe.get("provider") == "composed_panda_push"
            if request["resource_instances"] and not resource_provider:
                raise HTTPException(422, "该配方不能消费固定资源实例")
            if resource_provider and (self.resource_bindings is None or not request["resource_instances"]):
                raise HTTPException(422, "固定资源生成需要已采样实例及本机消费服务")
            reasons = [] if recipe.get("available") else [recipe.get("reason") or "该配方尚未完成真实生成验收"]
            execution = recipe.get("execution", {})
            resource_binding = None
            if resource_provider and recipe.get("available"):
                if request["max_candidates"] > len(request["resource_instances"]):
                    raise HTTPException(422, "候选预算不能超过所选固定实例数量")
                resource_binding = self.resource_bindings.freeze(request["resource_instances"], execution)
                if request["max_steps"] > resource_binding["instances"][0]["task"]["data"]["max_steps"]:
                    raise HTTPException(422, "生成步数不得超过固定任务版本的max_steps")
            if not isinstance(execution.get("python"), str) or not Path(execution.get("python", "")).is_absolute():
                reasons.append("生成运行时没有冻结的 Python 解释器")
            source = None
            method = str(recipe.get("method", "")).upper()
            dataset_replay = method == "SOURCE_REPLAY" and recipe.get("source_kind") == "dataset"
            if method == "SOURCE_REPLAY" and not dataset_replay:
                count = len(execution.get("official_source", {}).get("episodes", []))
                if request["max_candidates"] > count:
                    reasons.append(f"官方源只有 {count} 条示范，候选预算不可超过源数量")
                else:
                    from .source_replay import source_family
                    known = self._families()
                    selection = {"execution": execution, "request": request}
                    if any(known.get(source_family(selection, i), request["split"]) != request["split"]
                           for i in range(request["max_candidates"])):
                        reasons.append("所选官方源示范已属于另一数据划分；同源重放不能跨 TRAIN/DEV")
            augmentation = method in {"DEMO_AUGMENT", "SOURCE_AUGMENTATION", "DEMO_AUGMENTATION"}
            official_mimicgen = _official_mimicgen_lineage(recipe)
            if official_mimicgen:
                if request.get("source_dataset_id"):
                    raise HTTPException(422, "官方 MimicGen 配方使用固定源池，不能指定已发布源数据集")
                try:
                    lineage = official_mimicgen.families({"recipe": recipe, "execution": execution})
                    known = self._families()
                    owners = [lineage["pool_family"], *lineage["source_families"].values()]
                    if any(known.get(family, request["split"]) != request["split"] for family in owners):
                        reasons.append("官方 MimicGen 源池或源示范已属于另一数据划分；同源数据不能跨 TRAIN/DEV")
                except (ValueError, KeyError, TypeError) as exc:
                    reasons.append("官方 MimicGen 源池完整性检查失败：" + str(exc))
            elif augmentation or dataset_replay:
                if not request.get("source_dataset_id"):
                    reasons.append("示范派生需要选择已发布源数据集")
                else:
                    manifest = self.dataset(request["source_dataset_id"])
                    if manifest["status"] != "READY" or not manifest["accepted_episodes"]:
                        reasons.append("示范扩增只接受非空 READY 数据集")
                    if manifest.get("task_id") != recipe["task_id"]:
                        reasons.append("源示范任务与配方不一致")
                    splits = {v["split"] for v in manifest["episodes"]}
                    if splits != {request["split"]}:
                        reasons.append("源示范及派生数据必须保持同一 TRAIN/DEV 划分，TEST 禁止扩增")
                    source = {"dataset_id": manifest["id"], "directory": str(self.dataset_directory(manifest["id"])), "manifest": manifest}
                    if dataset_replay and request["max_candidates"] > len(manifest["episodes"]):
                        reasons.append(f"源数据集只有 {len(manifest['episodes'])} 条示范，重放候选不能重复")
                    try:
                        if recipe.get("provider") in {"maniskill_native_augmentation", "robotwin_native_augmentation", *NATIVE_DATASET_PORTS}:
                            from .native_augmentation import validate_source_manifest
                            validate_source_manifest(manifest)
                        required = recipe.get("source_required_fields", [])
                        for metadata, arrays in iter_episodes(source["directory"]):
                            missing = [name for name in required if name not in arrays]
                            if missing:
                                reasons.append("源示范缺少扩增字段：" + ", ".join(missing))
                            if dataset_replay:
                                if (recipe.get("provider") not in NATIVE_DATASET_PORTS
                                        or NATIVE_DATASET_PORTS[recipe["provider"]] != recipe.get("backend_id")
                                        or recipe.get("source_transfer_policy") != "REGISTERED_NATIVE_PORT"):
                                    reasons.append("源数据集重放没有注册的跨引擎语义适配器")
                                else:
                                    from .robotwin_native_ports.source import source_reasons
                                    reasons.extend(source_reasons(recipe, metadata, arrays))
                            elif recipe.get("source_transfer_policy", "SAME_BINDING") != "VALIDATED_RETARGET":
                                provenance = metadata["provenance"]
                                if recipe.get("provider") in {"maniskill_native_augmentation", "robotwin_native_augmentation"}:
                                    provenance = metadata.get("profile", {})
                                for field in ("backend_id", "robot_id", "control_mode", "task_spec_sha256"):
                                    if recipe.get(field) is not None and provenance.get(field) != recipe[field]:
                                        reasons.append("源示范的 " + field + " 与 SAME_BINDING 配方不一致")
                            elif not recipe.get("retarget_adapter_id") or not recipe.get("retarget_validation_evidence"):
                                reasons.append("跨绑定扩增缺少已验证的 retarget adapter 与证据")
                            if recipe.get("provider") in {"portable_mujoco", "portable_isaacsim"}:
                                reasons.extend(_portable_source_reasons(recipe, metadata, arrays))
                            if recipe.get("provider") == "maniskill_native_augmentation":
                                from .native_augmentation import source_reasons
                                reasons.extend(source_reasons(recipe, metadata, arrays))
                            if recipe.get("provider") == "robotwin_native_augmentation":
                                from .robotwin_augmentation import source_reasons
                                reasons.extend(source_reasons(recipe, metadata, arrays))
                    except (ValueError, OSError, KeyError) as exc:
                        reasons.append("源示范完整性检查失败：" + str(exc))
            elif request.get("source_dataset_id"):
                raise HTTPException(422, "该配方不能指定已发布源数据集")
            plan = {"schema_version": "generation-plan.v1", "id": identifier("gplan"), "created_at": now(),
                    "status": "BLOCKED" if reasons else "READY", "reasons": reasons, "request": request,
                    "recipe": recipe, "execution": execution, "worker_code_sha256": code_identity()}
            if source:
                plan["source"] = source
            if resource_binding:
                plan["resource_binding"] = resource_binding
                self._merge_families(self.resource_bindings.families(plan))
            plan["sha256"] = digest(plan)
            if resource_binding:
                self.resource_bindings.pin_plan(plan)
            try:
                atomic_json(self._resource("plans", plan["id"]), plan)
            except BaseException:
                if resource_binding:
                    self.resource_bindings.release_plan(plan)
                raise
            if previous:
                atomic_json(previous["path"], dict(previous, id=plan["id"]))
            return plan

    def _verify_plan(self, plan):
        archive = self.root / "archived-plans.json"
        if archive.exists() and plan["id"] in read_json(archive):
            raise HTTPException(409, "生成计划已归档，请创建新计划")
        if plan.get("sha256") != digest({k: v for k, v in plan.items() if k != "sha256"}):
            raise HTTPException(409, "生成计划摘要无效")
        if plan["status"] != "READY":
            raise HTTPException(409, "生成计划被阻止：" + "；".join(plan["reasons"]))
        current = self._current_recipe(plan["recipe"]["id"])
        if not current or not current.get("available"):
            raise HTTPException(409, "生成配方当前不可执行")
        for key in ("identity_sha256", "execution", "provider", "release", "task_id", "method", "robot_id", "control_mode",
                    "source_required_fields", "source_transfer_policy", "source_adapter", "source_kind", "sampling", "quality", "task_spec_sha256"):
            if current.get(key) != plan["recipe"].get(key):
                raise HTTPException(409, "生成配方或运行身份已改变，请重新创建计划")
        if plan["worker_code_sha256"] != code_identity():
            raise HTTPException(409, "生成代码已改变，请重新创建计划")
        if plan.get("resource_binding"):
            if self.resource_bindings is None:
                raise HTTPException(409, "固定资源消费服务不可用")
            self.resource_bindings.verify(plan)
            self._merge_families(self.resource_bindings.families(plan))
        if plan["recipe"].get("method") == "SOURCE_REPLAY" and plan["recipe"].get("source_kind") != "dataset":
            from .source_replay import source_family
            known = self._families()
            if any(known.get(source_family(plan, i), plan["request"]["split"]) != plan["request"]["split"]
                   for i in range(plan["request"]["max_candidates"])):
                raise HTTPException(409, "所选官方源示范已属于另一数据划分")
        official_mimicgen = _official_mimicgen_lineage(plan["recipe"])
        if official_mimicgen:
            try:
                lineage = official_mimicgen.families(plan)
                known = self._families()
                owners = [lineage["pool_family"], *lineage["source_families"].values()]
                if any(known.get(family, plan["request"]["split"]) != plan["request"]["split"] for family in owners):
                    raise ValueError("官方 MimicGen 源池或源示范已属于另一数据划分")
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(409, str(exc)) from exc
        if plan.get("source"):
            source = self.dataset(plan["source"]["dataset_id"])
            if source["sha256"] != plan["source"]["manifest"]["sha256"]:
                raise HTTPException(409, "源数据集身份已改变")
            # Validate source arrays before giving native workers any source paths.
            for _ in iter_episodes(self.dataset_directory(source["id"])):
                pass

    def submit(self, plan_id, key=None, *, retry_of=None):
        with self.lock:
            request = {"plan_id": plan_id, "retry_of": retry_of}
            previous = self._idempotent("submit", key, request)
            if previous and previous.get("id"):
                return self.job(previous["id"])
            plan = self.plan(plan_id)
            self._verify_plan(plan)
            if retry_of:
                parent = self.job(retry_of)
                if parent["status"] not in TERMINAL or parent["status"] == "succeeded":
                    raise HTTPException(409, "仅未完成目标的已结束生成作业可重试")
                if retry_of in self.processes or retry_of in self.executing:
                    raise HTTPException(409, "作业仍在完成取消收尾和数据发布，请稍后重试")
                if any(v.get("retry_of") == retry_of for v in self.list_jobs()["items"]):
                    raise HTTPException(409, "此作业已创建重试，请查看已有重试作业")
            else:
                parent = None
                if any(v["plan_id"] == plan_id and not v.get("retry_of") for v in self.list_jobs()["items"]):
                    raise HTTPException(409, "此计划已执行；请查看原作业或显式重试")
            job_id = identifier("gen")
            job = {"id": job_id, "plan_id": plan_id, "recipe_id": plan["recipe"]["id"], "status": "queued",
                   "created_at": now(), "started_at": None, "finished_at": None,
                   "requested_episodes": plan["request"]["target_episodes"], "accepted_episodes": 0,
                   "attempted_candidates": 0, "rejected_candidates": 0, "dataset_id": None,
                   "error": None, "stopped_reason": None, "retry_of": retry_of,
                   "lineage_id": parent["lineage_id"] if parent else job_id}
            directory = self._job_dir(job_id)
            directory.mkdir(parents=True)
            candidates = []
            if parent:
                candidates = self._candidates(parent["id"])
                for candidate in candidates:
                    if candidate["status"] == "accepted":
                        metadata, _ = read_episode(self._job_dir(parent["id"]), candidate["episode_path"])
                        for name in (candidate["episode_path"], metadata["array_file"]):
                            destination = safe_path(directory, name)
                            destination.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(safe_path(self._job_dir(parent["id"]), name), destination)
                job.update(self._counts(candidates))
            atomic_json(directory / "candidates.json", candidates)
            if plan.get("resource_binding"):
                self.resource_bindings.pin_job(plan, job_id)
            atomic_json(self._resource("jobs", job_id), job)
            if previous:
                atomic_json(previous["path"], dict(previous, id=job_id))
            self.log(job_id, "生成计划已冻结，等待本机计算资源。")
            self.queue.put(job_id)
            return job

    @staticmethod
    def _counts(candidates):
        accepted = sum(v["status"] == "accepted" for v in candidates)
        return {"accepted_episodes": accepted, "attempted_candidates": len(candidates), "rejected_candidates": len(candidates) - accepted}

    def _candidates(self, job_id):
        path = self._job_dir(job_id) / "candidates.json"
        return read_json(path, max_bytes=64 * 1024**2) if path.exists() else []

    def _candidate(self, job_id, report):
        with self.lock:
            plan = self.plan(self.job(job_id)["plan_id"])
            report = dict(report)
            if type(report.get("index")) is not int or not 0 <= report["index"] < plan["request"]["max_candidates"]:
                raise ValueError("Provider candidate index exceeds its frozen budget")
            if report.get("candidate_id") != "candidate-" + format(report["index"], "06d"):
                raise ValueError("Candidate identity differs from its stable index")
            valid_statuses = {"accepted", "rejected", "error"} if plan.get("resource_binding") else {"accepted", "rejected"}
            if report.get("status") not in valid_statuses or type(report.get("seed")) is not int:
                raise ValueError("Provider candidate report is incomplete")
            if plan.get("resource_binding"):
                self.resource_bindings.validate_candidate(plan, report)
            candidates = self._candidates(job_id)
            previous = next((v for v in candidates if v["index"] == report["index"]), None)
            if previous:
                if previous == report or (previous.get("reason") == "byte_budget" and previous["seed"] == report["seed"]):
                    return previous
                raise ValueError("Completed candidate cannot be changed or re-published")
            if report["status"] == "accepted":
                metadata, _ = read_episode(self._job_dir(job_id), report["episode_path"], max_bytes=min(plan["request"]["max_bytes"], MAX_BYTES))
                if metadata["candidate_id"] != report["candidate_id"] or metadata["quality"].get("accepted") is not True or metadata["quality"].get("native_success") is not True:
                    raise ValueError("Accepted candidate lacks complete quality evidence")
                if plan.get("resource_binding"):
                    self.resource_bindings.validate_candidate(plan, report, metadata)
                used = 0
                for value in [*candidates, report]:
                    if value["status"] == "accepted":
                        index_path = safe_path(self._job_dir(job_id), value["episode_path"])
                        info = read_json(index_path)
                        used += index_path.stat().st_size + info["size_bytes"]
                if used > plan["request"]["max_bytes"]:
                    safe_path(self._job_dir(job_id), report["episode_path"]).unlink()
                    safe_path(self._job_dir(job_id), metadata["array_file"]).unlink()
                    report = {key: report[key] for key in ("candidate_id", "index", "seed")}
                    report.update(status="rejected", reason="byte_budget")
            candidates.append(report)
            candidates.sort(key=lambda v: v["index"])
            if self._counts(candidates)["accepted_episodes"] > plan["request"]["target_episodes"]:
                raise ValueError("Provider exceeded its accepted episode target")
            atomic_json(self._job_dir(job_id) / "candidates.json", candidates)
            self._update(job_id, **self._counts(candidates))
            return report

    def log(self, job_id, message, level="info"):
        with self.lock:
            path = self._job_dir(job_id) / "logs.jsonl"
            if path.exists() and path.stat().st_size > 32 * 1024 * 1024:
                return  # Native diagnostics must not consume an unbounded disk budget.
            if job_id not in self.log_cursors:
                if path.exists():
                    with path.open() as stream:
                        self.log_cursors[job_id] = sum(1 for _ in stream)
                else:
                    self.log_cursors[job_id] = 0
            cursor = self.log_cursors[job_id] + 1
            record = {"cursor": cursor, "time": now(), "level": level, "message": str(message)[:16000]}
            with path.open("a") as stream:
                stream.write(canonical(record).decode() + "\n")
            self.log_cursors[job_id] = cursor

    def logs(self, job_id, cursor=0):
        self.job(job_id)
        path = self._job_dir(job_id) / "logs.jsonl"
        with self.lock:
            values = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        selected = [v for v in values if v["cursor"] > cursor][:2000]
        return {"lines": selected, "cursor": selected[-1]["cursor"] if selected else cursor}

    def cancel(self, job_id):
        with self.lock:
            job = self.job(job_id)
            if job["status"] in TERMINAL:
                return job
            process = self.processes.get(job_id)
            self._update(job_id, status="cancelled", finished_at=now(), stopped_reason="user_cancelled")
        if process is not None:
            self.manager.terminate(process)
        self.log(job_id, "已取消；完整候选保留，未完成回合不会发布。")
        return self.job(job_id)

    def retry(self, job_id, key=None):
        job = self.job(job_id)
        return self.submit(job["plan_id"], key, retry_of=job_id)

    def _dispatch(self):
        while not self.stop.is_set():
            job_id = self.queue.get()
            if job_id is None:
                return
            with self.lock:
                if job_id in self.executing or self.job(job_id)["status"] != "queued":
                    continue
                self.executing.add(job_id)
            try:
                self._execute(job_id)
            except Exception as exc:
                if hasattr(self.manager.compute_lock, "assert_owner"):
                    self.manager.compute_lock.assert_owner()
                self.log(job_id, str(exc), "error")
                if self.job(job_id)["status"] not in TERMINAL:
                    self._update(job_id, status="failed", finished_at=now(), error=str(exc))
            finally:
                with self.lock:
                    self.executing.discard(job_id)

    @staticmethod
    def _capacity_mode(plan):
        # Admission comes from the freshly verified server-side resource binding.
        # User-supplied resource labels never grant shared execution.
        return "cpu_shared" if (plan.get("resource_binding")
            and plan.get("recipe", {}).get("provider") == "composed_panda_push"
            and plan.get("execution", {}).get("local_execution_profile") == "composed-panda-software-egl.v1") else "exclusive"

    def _assert_capacity(self, job_id):
        lease = self.capacity_leases.get(job_id)
        if lease is not None:
            lease.assert_current()

    def _execute(self, job_id):
        with self.lock:
            if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                return
            plan = self.plan(self.job(job_id)["plan_id"])
            self._verify_plan(plan)
            mode = self._capacity_mode(plan)
        capacity = self.manager.compute_lock
        capacity_lease = None
        if hasattr(capacity, "claim"):
            capacity_lease = capacity.claim("generation", job_id, mode=mode,
                cancel=lambda: self.stop.is_set() or self.job(job_id)["status"] != "queued")
            if capacity_lease is None:
                return
            self.capacity_leases[job_id] = capacity_lease
        else:
            # Legacy unit fixtures provide a threading.Lock. Production Manager
            # always provides persistent ExecutionCapacity and never uses this path.
            while not self.stop.is_set() and self.job(job_id)["status"] == "queued":
                if capacity.acquire(timeout=.25):
                    break
            else:
                return
        lease = None
        process = None
        outcome = "failed"
        try:
            with self.lock:
                self._assert_capacity(job_id)
                if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                    return
                plan = self.plan(self.job(job_id)["plan_id"])
                self._verify_plan(plan)
                directory = self._job_dir(job_id)
                candidates = self._candidates(job_id)
                spec = dict(plan, runtime_job_id=job_id,
                            resume={"completed_indices": [v["index"] for v in candidates], "accepted_episodes": self._counts(candidates)["accepted_episodes"]})
                atomic_json(directory / "spec.json", spec)
                env = os.environ.copy()
                env.update(PYTHONUNBUFFERED="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4", MUJOCO_GL="egl", OMNI_KIT_ACCEPT_EULA="YES")
                env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
                pass_fds = capacity_lease.pass_fds if capacity_lease else ()
                if mode == "cpu_shared":
                    env.update(MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl", LIBGL_ALWAYS_SOFTWARE="1",
                        __EGL_VENDOR_LIBRARY_FILENAMES="/usr/share/glvnd/egl_vendor.d/50_mesa.json",
                        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", LP_NUM_THREADS="1")
                    env.pop("MUJOCO_EGL_DEVICE_ID", None)
                if plan.get("resource_binding"):
                    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", LP_NUM_THREADS="1")
                    pending_lease = self.resource_bindings.prepare(plan, job_id)
                    prepared = pending_lease.__enter__()
                    lease = pending_lease
                    pass_fds = tuple(dict.fromkeys((*pass_fds, *prepared["pass_fds"])))
                process = subprocess.Popen([plan["execution"]["python"], "-u", str(WORKER_SCRIPT), "--spec", str(directory / "spec.json"), "--output-dir", str(directory)],
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=ROOT, env=env,
                                           text=True, encoding="utf-8", errors="replace", start_new_session=True,
                                           pass_fds=pass_fds)
                self.processes[job_id] = process
                self._update(job_id, status="running", started_at=now(), execution_capacity={
                    "mode": mode, "lease_id": capacity_lease.id if capacity_lease else None,
                    "fencing_token": capacity_lease.fencing_token if capacity_lease else None,
                    "renderer": "EGL_MESA_device_software" if mode == "cpu_shared" else "provider_default"})
            lines = queue.Queue()
            def reader():
                try:
                    for line in process.stdout:
                        lines.put(line)
                finally:
                    lines.put(None)
            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            deadline, error, stop_reason = time.monotonic() + plan["request"]["max_wall_seconds"], None, None
            budget_checked = 0.
            try:
                while True:
                    if self.stop.is_set() or self.job(job_id)["status"] == "cancelled":
                        self.manager.terminate(process)
                    if time.monotonic() > deadline:
                        error = "生成达到冻结的运行时间预算"
                        stop_reason = "wall_budget"
                        self.manager.terminate(process)
                    if time.monotonic() - budget_checked >= 1:
                        budget_checked = time.monotonic()
                        stored = sum(path.stat().st_size for path in (directory / "episodes").glob("*") if path.is_file())
                        if stored > plan["request"]["max_bytes"]:
                            error = "生成达到冻结的数据字节预算"
                            stop_reason = "byte_budget"
                            self.manager.terminate(process)
                    try:
                        line = lines.get(timeout=.25)
                    except queue.Empty:
                        continue
                    if line is None:
                        break
                    self.log(job_id, line.rstrip())
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("type") == "candidate":
                        self._assert_capacity(job_id)
                        recorded = self._candidate(job_id, {k: v for k, v in event.items() if k != "type"})
                        if recorded.get("reason") == "byte_budget":
                            error = "生成达到冻结的数据字节预算"
                            stop_reason = "byte_budget"
                            self.manager.terminate(process)
                code = process.wait(timeout=10)
                result_path = directory / "provider-result.json"
                result = read_json(result_path, max_bytes=64 * 1024**2) if result_path.exists() and code == 0 else {}
                for report in result.get("candidates", []):
                    self._assert_capacity(job_id)
                    self._candidate(job_id, report)
                if code and not error:
                    error = f"生成执行器退出码 {code}；请查看日志。"
                    stop_reason = "worker_error"
                if code == 0 and not result_path.is_file():
                    error = "生成执行器未生成最终候选报告；已完整记录的数据仍保留。"
                    stop_reason = "worker_report_missing"
                self._assert_capacity(job_id)
                manifest = self._publish_job(job_id, plan)
                job = self.job(job_id)
                changes = {"dataset_id": manifest["id"] if manifest else None,
                           "stopped_reason": stop_reason or result.get("stopped_reason") or "completed"}
                if job["status"] != "cancelled":
                    status = "interrupted" if self.stop.is_set() else ("succeeded" if manifest and manifest["status"] == "READY" and not error else "partial" if manifest and manifest["accepted_episodes"] else "failed")
                    changes.update(status=status, finished_at=now(), error=error)
                else:
                    changes["stopped_reason"] = job["stopped_reason"]
                self._assert_capacity(job_id)
                self._update(job_id, **changes)
                status = self.job(job_id)["status"]
                outcome = {"succeeded": "completed", "partial": "completed", "cancelled": "cancelled", "interrupted": "interrupted"}.get(status, "failed")
            finally:
                self.manager.terminate(process)
                if process.stdout:
                    process.stdout.close()
                thread.join(timeout=2)
                with self.lock:
                    self.processes.pop(job_id, None)
        finally:
            try:
                if process is not None:
                    self.manager.terminate(process)
                    process.wait(timeout=10)
                    if process.stdout:
                        process.stdout.close()
                if lease is not None:
                    lease.__exit__(*sys.exc_info())
            finally:
                if capacity_lease is not None:
                    capacity_lease.release(outcome=outcome)
                    self.capacity_leases.pop(job_id, None)
                else:
                    capacity.release()

    def _families(self):
        path = self.root / "source-families.json"
        return read_json(path, max_bytes=64 * 1024**2) if path.exists() else {}

    def _family_aliases(self):
        path = self.root / "source-family-aliases.json"
        return read_json(path, max_bytes=64 * 1024**2) if path.exists() else {}

    def _merge_aliases(self, additions):
        aliases = self._family_aliases()
        for fingerprint, family in additions.items():
            if fingerprint in aliases and aliases[fingerprint] != family:
                raise HTTPException(409, "相同来源刚被另一作业登记，请重新提交以复用该源家族")
            aliases[fingerprint] = family
        return aliases

    def _merge_families(self, additions):
        """Caller holds lock; concurrent CPU imports cannot replace other families."""
        families = self._families()
        for family, split in additions.items():
            if family in families and families[family] != split:
                raise HTTPException(409, "A source family cannot cross dataset splits")
            families[family] = split
        return families

    def _publish_job(self, job_id, plan):
        candidates = self._candidates(job_id)
        accepted = [v for v in candidates if v["status"] == "accepted"]
        directory = self._job_dir(job_id)
        publication = directory / "publication"
        publication.mkdir(exist_ok=True)
        paths = []
        families = {}
        aliases = self._family_aliases()
        official_mimicgen = _official_mimicgen_lineage(plan["recipe"])
        if plan.get("resource_binding"):
            families.update(self.resource_bindings.families(plan))
        for candidate in accepted:
            metadata, arrays = read_episode(directory, candidate["episode_path"])
            if plan.get("resource_binding"):
                family = self.resource_bindings.validate_candidate(plan, candidate, metadata)
            elif official_mimicgen:
                family = official_mimicgen.validate_episode(plan, metadata)
                lineage = official_mimicgen.families(plan)
                # Reserve the entire pool, including sources not picked in this episode.
                for owner in [family, *lineage["source_families"].values()]:
                    families[owner] = plan["request"]["split"]
            elif plan.get("source"):
                sources = plan["source"]["manifest"]["episodes"]
                family = metadata.get("source_family_id")
                if plan["recipe"].get("provider") in {"maniskill_native_augmentation", "robotwin_native_augmentation", *NATIVE_DATASET_PORTS}:
                    from .native_augmentation import source_family
                    family = source_family(plan, metadata)
                if plan["recipe"].get("source_kind") == "dataset":
                    from .robotwin_native_ports.source import selected_episode
                    selected = selected_episode(plan, candidate["index"])
                    if metadata["provenance"].get("source_episode_sha256") != selected["sha256"]:
                        raise ValueError("Dataset replay changed its finite selected source episode")
                if family not in {v["source_family_id"] for v in sources}:
                    raise ValueError("Augmented episode lost its source family")
            elif plan["recipe"].get("method") == "SOURCE_REPLAY":
                from .source_replay import selected_episode, source_family
                source = plan["execution"]["official_source"]["source"]
                if (metadata["provenance"].get("source_sha256") != source["sha256"] or
                        metadata["provenance"].get("source_episode") != selected_episode(plan, candidate["index"])["key"]):
                    raise ValueError("Replay episode lost its pinned official source identity")
                family = source_family(plan, candidate["index"])
                # Keep canonical source ownership even when byte-identical output
                # was previously imported under another alias.
                families[family] = plan["request"]["split"]
            else:
                family = "family-" + digest({"recipe_id": plan["recipe"]["id"], "release": plan["recipe"].get("release"),
                                             "task_id": plan["recipe"]["task_id"], "seed": candidate["seed"]})
            fingerprint = source_fingerprint(metadata, arrays)
            if official_mimicgen or plan.get("resource_binding"):
                # A preexisting byte alias still owns its split, while published
                # MimicGen metadata always names the canonical input pool.
                previous_alias = aliases.get(fingerprint)
                if previous_alias:
                    families[previous_alias] = plan["request"]["split"]
                aliases.setdefault(fingerprint, family)
            else:
                family = aliases.get(fingerprint, family)
                aliases[fingerprint] = family
            split = plan["request"]["split"]
            if family in families and families[family] != split:
                raise ValueError("A source family cannot cross dataset splits")
            families[family] = split
            families["source-" + fingerprint] = split
            metadata = {k: v for k, v in metadata.items() if k not in {"sha256", "schema_version", "array_file", "array_sha256", "size_bytes", "arrays", "T", "uncompressed_bytes", "candidate_id"}}
            metadata.update(source_family_id=family, split=split)
            path = "episodes/" + candidate["candidate_id"] + ".json"
            if not (publication / path).exists():
                path = write_episode(publication, candidate["candidate_id"], arrays, metadata)
            paths.append(path)
        target = plan["request"]["target_episodes"]
        status = "READY" if len(accepted) >= target else "PARTIAL" if accepted else "REJECTED"
        job = self.job(job_id)
        manifest = {"id": "dataset-" + job_id, "generation_id": job_id, "lineage_id": job["lineage_id"],
                    "parent_dataset_id": self.job(job["retry_of"]).get("dataset_id") if job.get("retry_of") else None,
                    "created_at": now(), "status": status, "task_id": plan["recipe"]["task_id"], "recipe_id": plan["recipe"]["id"],
                    "target_episodes": target, "split": plan["request"]["split"], "plan_sha256": plan["sha256"],
                    "execution": plan["execution"], "source_dataset_id": plan["request"].get("source_dataset_id"),
                    "attempted_candidates": len(candidates), "rejected_candidates": len(candidates) - len(accepted),
                    "quality_origin": "native_generation", "format_verified": True, "native_success_verified": True}
        if plan.get("resource_binding"):
            binding = plan["resource_binding"]
            from ..resources.service import reference
            manifest.update(provider=plan["recipe"]["provider"], native_success_verified=bool(accepted),
                resource_binding={"schema_version": binding["schema_version"],
                    "identity_sha256": binding["identity_sha256"],
                    "adapter_identity_sha256": binding["adapter_identity_sha256"],
                    "files": binding["files"], "instances": [
                        {"instance": reference(item["instance"]), "task": reference(item["task"]),
                         "scene": reference(item["scene"]), "snapshot_sha256": item["snapshot"]["sha256"],
                         "source_family_id": item["source_family_id"]}
                        for item in binding["instances"]]})
        with self.lock:
            self._assert_capacity(job_id)
            families = self._merge_families(families)
            aliases = self._merge_aliases(aliases)
            if self.dataset_assets is not None:
                self.dataset_assets.reserve_families(families)
            # Reserve lineage before publishing. A crash can retain a reservation,
            # but can never make an already-published family's split disappear.
            atomic_json(self.root / "source-families.json", families)
            atomic_json(self.root / "source-family-aliases.json", aliases)
            result = publish_dataset(publication, self.datasets, manifest, paths, max_bytes=plan["request"]["max_bytes"])
            if plan.get("resource_binding"):
                self.resource_bindings.pin_dataset(plan, result["id"])
        self._link_dataset(result)
        return result

    def dataset_directory(self, dataset_id):
        if not isinstance(dataset_id, str) or Path(dataset_id).name != dataset_id or dataset_id in {".", ".."}:
            raise HTTPException(404, "数据集不存在")
        directory = safe_path(self.datasets, dataset_id)
        if not (directory / "manifest.json").is_file():
            raise HTTPException(404, "数据集不存在")
        return directory

    def dataset(self, dataset_id):
        manifest = read_manifest(self.dataset_directory(dataset_id))
        self._link_dataset(manifest)
        return manifest

    def list_datasets(self):
        values = [read_manifest(path.parent) for path in self.datasets.glob("*/manifest.json") if not path.parent.name.startswith(".")]
        return {"items": sorted(values, key=lambda v: v["created_at"], reverse=True)}

    def download(self, dataset_id):
        with self.lock:
            directory = self.dataset_directory(dataset_id)
            exports = self.root / "exports"
            exports.mkdir(exist_ok=True)
            path = exports / (dataset_id + ".zip")
            return export_dataset(directory, path)

    def import_archive(self, archive):
        """Validate untrusted ZIP/NPZ in a separate bounded CPU process."""
        import_id = identifier("import")
        staging = self.root / "imports" / import_id
        staging.parent.mkdir(exist_ok=True)
        environment = os.environ.copy()
        environment.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
        environment["PYTHONPATH"] = str(ROOT) + os.pathsep + environment.get("PYTHONPATH", "")
        try:
            completed = subprocess.run([sys.executable, str(WORKER_SCRIPT), "--import-archive", str(archive), "--output-dir", str(staging), "--max-bytes", str(MAX_BYTES)],
                                       capture_output=True, text=True, env=environment, cwd=ROOT, timeout=45)
            if completed.returncode:
                raise HTTPException(422, "导入文件未通过独立校验：" + completed.stdout[-1500:])
            original = read_manifest(staging)
            normalized = staging / "normalized"
            normalized.mkdir()
            paths, families = [], {}
            aliases = self._family_aliases()
            splits = set()
            for index, (metadata, arrays) in enumerate(iter_episodes(staging)):
                fingerprint = source_fingerprint(metadata, arrays)
                family = aliases.get(fingerprint, "source-" + fingerprint)
                aliases[fingerprint] = family
                split = metadata["split"]
                if family in families and families[family] != split:
                    raise HTTPException(409, "同一源示范已存在于另一数据划分")
                families[family] = split
                families["source-" + fingerprint] = split
                splits.add(split)
                metadata = {k: v for k, v in metadata.items() if k not in {"sha256", "schema_version", "array_file", "array_sha256", "size_bytes", "arrays", "T", "uncompressed_bytes", "candidate_id"}}
                metadata.update(source_family_id=family)
                metadata["provenance"] = dict(metadata["provenance"], import_origin_sha256=file_digest(archive), external_quality_claim=True)
                paths.append(write_episode(normalized, "candidate-" + format(index, "06d"), arrays, metadata))
            if not paths or len(splits) != 1:
                raise HTTPException(422, "导入必须包含非空、同一划分的完整示范")
            manifest = {"id": identifier("dataset"), "created_at": now(), "status": "READY", "task_id": original.get("task_id"),
                        "recipe_id": None, "generation_id": None, "target_episodes": len(paths), "split": next(iter(splits)),
                        "quality_origin": "imported_claim_structurally_validated", "format_verified": True,
                        "native_success_verified": False, "source_archive_sha256": file_digest(archive)}
            with self.lock:
                families = self._merge_families(families)
                aliases = self._merge_aliases(aliases)
                if self.dataset_assets is not None:
                    self.dataset_assets.reserve_families(families)
                atomic_json(self.root / "source-families.json", families)
                atomic_json(self.root / "source-family-aliases.json", aliases)
                result = publish_dataset(normalized, self.datasets, manifest, paths)
            self._link_dataset(result)
            return result
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(422, "导入校验超过 CPU 时间预算") from exc
        finally:
            if staging.exists():
                shutil.rmtree(staging)
