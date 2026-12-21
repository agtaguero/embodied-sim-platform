"""Durable local generation jobs and independent dataset publication."""
from __future__ import annotations

from local_platform.persistence.business_queue import notify_submission
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import zipfile

from fastapi import HTTPException

from local_platform.worker_resources import DispatchPool
from local_platform.read_cache import ReadCache, file_stamp
from local_platform.generation.provider_registry import registration as provider_registration
from local_platform.generation.provider_registry import resource_mode as provider_resource_mode
from .records import GenerationRecords
from local_platform.data_assets.dataset import MAX_BYTES, atomic_json, export_dataset, iter_episodes, publish_dataset, read_episode, read_json, source_fingerprint, write_episode
from local_platform.data_assets.manifest import read_manifest
from local_platform.data_assets.relations import DatasetProvenance
from local_platform.native.content import canonical, digest, file_digest, safe_path
from local_platform.generation.acceptance import admission_display_fields
from local_platform.generation.contracts import GenerationRequest
from local_platform.generation_control.outcomes import candidate_counts
from local_platform.generation.exports import DatasetExportMixin
from local_platform.generation_control.dataset_lifecycle import DatasetLifecycleMixin
from local_platform.generation.catalog_snapshot import CatalogSnapshot
from local_platform.generation.native_validation import NativeValidationMixin, service_evidence
from local_platform.generation.worker import ROOT, code_identity
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

TERMINAL = {"succeeded", "partial", "failed", "cancelled", "interrupted"}
WORKER_SCRIPT = ROOT / "local_platform/generation/worker.py"


def _log_tail(stream, limit):
    """Read the newest JSON lines without scanning the entire job under the service lock."""
    end = stream.seek(0, os.SEEK_END)
    chunks, separators = [], 0
    # An extra separator discards any partial line at the start of the first
    # block. Split before decoding so a block can start inside a UTF-8 character.
    while end and separators <= limit:
        start = max(0, end - 65536)
        stream.seek(start)
        block = stream.read(end - start)
        chunks.append(block)
        separators += block.count(b"\n")
        end = start
    return b"".join(reversed(chunks)).splitlines()[-limit:]


def _official_ppo_horizon(recipe):
    """Official PPO keeps the complete native horizon before trimming to its last success."""
    provider = recipe.get("provider")
    if recipe.get("method") != "POLICY_ROLLOUT" or not str(provider).startswith("maniskill_official_ppo"):
        return None
    from local_platform.generation.maniskill_shared.profiles import ppo_profile
    horizon = ppo_profile(provider_registration(provider)["module"])["horizon"]
    if type(horizon) is not int or horizon <= 0:
        raise ValueError("Invalid official PPO horizon")
    return horizon


def _ppo_budget_reason(recipe, request):
    try:
        horizon = _official_ppo_horizon(recipe)
    except (OSError, ValueError, KeyError, TypeError):
        return "官方 PPO 的注册信息或原生时域配置缺失或无效，无法核验步数预算"
    if horizon is not None and request["max_steps"] < horizon:
        return f"官方 PPO 先完整执行 {horizon} 步原生时域再截取到最后一次成功，max_steps 不能少于 {horizon}"
    return None


def _official_mimicgen_lineage(recipe):
    if recipe.get("method") != "DEMO_AUGMENT" or recipe.get("source_kind") != "official":
        return None
    if recipe.get("provider") == "robocasa_mimicgen_public":
        from local_platform.generation.robocasa_mimicgen_public import lineage
        return lineage
    if recipe.get("provider") == "robocasa_mimicgen":
        from local_platform.generation import robocasa_mimicgen_lineage
        return robocasa_mimicgen_lineage
    if recipe.get("provider") == "robocasa_mimicgen_drawers":
        from local_platform.generation.robocasa_mimicgen_drawers import lineage as robocasa_mimicgen_drawers_lineage
        return robocasa_mimicgen_drawers_lineage
    from local_platform.generation.catalog import MIMICGEN_TASK_PROVIDERS, MIMICGEN_DYNAMIC_DOOR_PROVIDERS, MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS
    if recipe.get("provider") in MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS:
        from local_platform.generation.robocasa_mimicgen_open_multi_door import lineage as robocasa_mimicgen_open_multi_door_lineage
        return robocasa_mimicgen_open_multi_door_lineage
    if recipe.get("provider") in MIMICGEN_DYNAMIC_DOOR_PROVIDERS:
        from local_platform.generation import robocasa_mimicgen_multi_door_lineage
        return robocasa_mimicgen_multi_door_lineage
    if recipe.get("provider") in MIMICGEN_TASK_PROVIDERS:
        from local_platform.generation import robocasa_mimicgen_tasks_lineage
        return robocasa_mimicgen_tasks_lineage
    return None


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(prefix):
    return prefix + "-" + uuid.uuid4().hex[:20]


def with_validation_summary(recipe, proof, *, missing="unverified"):
    """Replace frozen display fields with counts for the current admission only."""
    result = dict(recipe)
    for name in ("validation_accepted_episodes", "validation_target_episodes", "validation_quantity_shortfall",
                 "validation_note", "validation_evidence_verified"):
        result.pop(name, None)
    result["validation_status"] = missing
    if proof:
        result.update(admission_display_fields(proof))
        result["validation_status"] = "validated_partial" if proof.get("status") == "accepted_partial" else "validated"
    return result


class GenerationService(NativeValidationMixin, DatasetExportMixin, DatasetLifecycleMixin):
    def __init__(self, manager, recipe_catalog, *, recipe_resolver=None):
        self.manager, self.recipe_catalog = manager, recipe_catalog
        self.recipe_resolver = recipe_resolver
        self._catalog_snapshot = CatalogSnapshot(self.catalog)
        self.root = Path(manager.directory) / "generation"
        self.records = GenerationRecords.from_environment(self.root)
        self.domain_files = getattr(manager, "domain_files", None)
        self.journal = None
        if self.domain_files is not None and self.records.database is not None:
            from .journal import GenerationJournal
            self.journal = GenerationJournal(self.records.database, self.domain_files)
        self.datasets = Path(manager.directory) / "datasets"
        self._job_options = ReadCache(max_entries=4096)
        self._source_options = ReadCache(max_entries=4096)
        for folder in (self.root / "plans", self.root / "jobs", self.root / "keys", self.datasets):
            folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.processes = {}
        self.log_cursors = {}
        self.thread = None
        self.threads = []
        self.dispatch_pool = None
        self.executing = set()
        self.capacity_leases = {}
        self.dataset_assets = None
        self.import_requests = None
        self.plan_checks = None
        self.validation_requests = None
        self.releases = None

    def catalog(self):
        value = self.recipe_catalog()
        return {"items": value} if isinstance(value, list) else value

    def catalog_snapshot(self, *, refresh=False, known_revision=None):
        value = self._catalog_snapshot.read(refresh=refresh)
        status = value["catalog_status"]
        revision = status["checked_at"] or "empty"
        if known_revision == revision:
            return {"catalog_status": status, "catalog_revision": revision, "unchanged": True}
        return {**value, "catalog_revision": revision}

    def _current_recipe(self, recipe_id):
        # Plans/submissions always resolve freshly; presentation snapshots must
        # never authorize execution. Custom catalogs retain the original path.
        cluster = getattr(self.manager, "cluster_execution", None)
        if self.releases is not None:
            return self.releases.resolve(recipe_id)
        if cluster is not None:
            from local_platform.cluster_execution.runner import RemoteWorkerRunner
            from local_platform.generation.catalog import recipe_definitions
            declared = next((row for row, _runtime in recipe_definitions() if row["id"] == recipe_id), None)
            if declared is None:
                return None
            route = "generation." + declared["provider"]
            expected = cluster.profile_for("cli.generation", route=route)
            checked = RemoteWorkerRunner(cluster).run("generation_freeze", identifier("gfreeze"),
                "generation.freeze", {"recipe_id": recipe_id}, route=route, cancelled=self.stop.is_set)
            with checked:
                recipe = self.bound_recipe(recipe_id, route, expected, checked)
                checked.handle.cleanup_inputs()
                return recipe
        if self.recipe_resolver is not None:
            return self.recipe_resolver(recipe_id)
        return next((item for item in self.catalog()["items"] if item["id"] == recipe_id), None)

    def bound_recipe(self, recipe_id, route, expected, checked):
        return self.bind_result(recipe_id, route, expected, checked.result, checked.attempt)

    def bind_result(self, recipe_id, route, expected, result, attempt):
        binding = result["cluster"]
        recipe = result["recipe"]
        if (recipe["id"] != recipe_id or binding["image_digest"] != expected.image
                or binding["profile_sha256"] != expected.sha256):
            raise HTTPException(409, "生成预检必须使用所选配方及实际生成任务的冻结镜像与资源profile")
        identity_fields = {"recipe_identity": recipe["identity_sha256"], "image_digest": expected.image,
                           "profile_sha256": expected.sha256, "worker_code_sha256": result["worker_code_sha256"]}
        if "generation_release" in result:
            identity_fields["release_target"] = result["generation_release"]["target"]
        identity = digest(identity_fields)
        proof = service_evidence(self, recipe_id, identity, release_target=identity_fields.get("release_target"))
        recipe = with_validation_summary(recipe, proof)
        recipe.update(identity_sha256=identity, available=bool(proof), validation_evidence=proof,
            reason="" if proof else "当前云端镜像尚未完成原生生成与官方导出验收；请创建原生验收作业",
            cluster={**binding, "route": route, "worker_code_sha256": result["worker_code_sha256"],
                     "preflight_attempt_id": attempt["attempt_id"],
                     "preflight_result_sha256": attempt["result_sha256"]})
        return recipe

    def start(self):
        with self.lock:
            if self.thread is not None:
                return
            remote_recovery = []
            cluster = getattr(self.manager, "cluster_execution", None)
            from local_platform.persistence.business_queue import for_capacity
            durable = for_capacity(getattr(self.manager, "compute_lock", None))
            for job in self.list_jobs()["items"]:
                if job["status"] not in TERMINAL:
                    state = durable.restart_state("generation", job["id"]) if durable else None
                    if state is not None:
                        if state in {"DISPATCHED", "ACTIVE"} and job["status"] == "running":
                            self._update(job["id"], status="queued", recovery_reason="reconciling_remote_attempt")
                        continue
                    if cluster is not None and any(row["scope"] == "generation" and row["run_id"] == job["id"]
                                                   for row in cluster.executor.store.list()):
                        self._update(job["id"], status="queued", recovery_reason="reconciling_remote_attempt")
                        remote_recovery.append(job["id"])
                        continue
                    if cluster is not None:
                        self._update(job["id"], status="interrupted", finished_at=now(),
                                     stopped_reason="needs_new_cluster_plan", recovery_reason="no_remote_attempt",
                                     error="历史作业没有可核验的云端 attempt；已保留原始数据，请在目标镜像创建新计划。")
                        continue
                    published = self.datasets / ("dataset-" + job["id"])
                    try:
                        if (published / "manifest.json").exists():
                            manifest = read_manifest(published)
                            for _ in iter_episodes(published):
                                pass
                            if manifest.get("generation_id") != job["id"]:
                                raise ValueError("Published dataset belongs to another generation")
                            completion_path = self._job_dir(job["id"]) / "completion.json"
                            try:
                                completion = read_json(completion_path) if completion_path.exists() else None
                            except (OSError, ValueError):
                                completion = None
                            plan = self.plan(job["plan_id"])
                            if (isinstance(completion, dict)
                                    and type(completion.get("worker_returncode")) is int
                                    and type(completion.get("interrupted")) is bool
                                    and "error" in completion
                                    and isinstance(completion.get("stopped_reason"), str)
                                    and completion.get("plan_sha256") == plan["sha256"]
                                    and manifest.get("plan_sha256") == plan["sha256"]
                                    and completion.get("counts") == self._counts(self._candidates(job["id"]))
                                    and completion["counts"]["accepted_episodes"] == manifest["accepted_episodes"]):
                                status = self._completion_status(manifest, completion)
                                error = completion["error"]
                                reason = completion["stopped_reason"]
                            else:
                                status, reason = "interrupted", "completion_unverified"
                                error = "已恢复发布数据，但缺少匹配的执行结束记录；不能确认作业成功。"
                            self._update(job["id"], status=status, error=error,
                                         dataset_id=manifest["id"], accepted_episodes=manifest["accepted_episodes"],
                                         finished_at=now(), stopped_reason=reason,
                                         recovery_reason="recovered_atomic_publication")
                            self._link_dataset(manifest)
                            continue
                    except (HTTPException, OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile) as exc:
                        # Leave publication/completion bytes intact for diagnosis;
                        # one damaged recovery must not disable the control plane.
                        self._update(job["id"], status="failed", finished_at=now(),
                                     stopped_reason="recovery_failed", recovery_reason="published_dataset_unreadable",
                                     error="已发布数据恢复失败：" + str(exc)[:1200])
                        continue
                    # A restart never repeats a candidate implicitly.
                    self._update(job["id"], status="interrupted", finished_at=now(),
                                 error="控制服务重启，候选边界已保留；请显式重试。")
                elif job.get("dataset_id") and (job.get("data_asset_registration_error") or not job.get("data_asset_binding")):
                    try:
                        manifest = self.dataset(job["dataset_id"])
                        self._link_dataset(manifest)
                    except (HTTPException, OSError, ValueError):
                        # Deleted or corrupt bytes remain unavailable; startup
                        # must neither recreate them nor change old job results.
                        pass
            self.stop.clear()
            self.queue = queue.Queue()
            self.dispatch_pool = DispatchPool(self.queue, self._dispatch_one, self.manager.compute_lock,
                                              self.stop, "generation-dispatch", business_lane="generation",
                                              resource_mode=lambda identifier: provider_resource_mode(
                                                  self.plan(self.job(identifier)["plan_id"])["recipe"]["provider"]),
                                              workload="execution").start()
            self.thread = self.dispatch_pool.thread
            self.threads = [self.thread]
            for job_id in remote_recovery:
                self.queue.put(job_id)

    def _link_dataset(self, manifest, *, inspection_receipt=None):
        """Recoverable metadata registration never repeats native generation."""
        if self.dataset_assets is None or not manifest.get("accepted_episodes"):
            return {}
        try:
            if inspection_receipt is None:
                binding = self.dataset_assets.ensure_published(manifest)
            else:
                binding = self.dataset_assets.ensure_published(manifest, receipt=inspection_receipt)
            changes = {"data_asset_binding": binding, "data_asset_registration_error": None}
        except (HTTPException, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            if inspection_receipt is not None:
                raise
            changes = {"data_asset_binding": None,
                       "data_asset_registration_error": str(exc.detail if isinstance(exc, HTTPException) else exc)[:1200]}
        return self._record_dataset_binding(manifest, changes)

    def _record_dataset_binding(self, manifest, changes):
        # Association is mutable operational metadata, outside the immutable manifest.
        bindings = self.root / "dataset-bindings"
        bindings.mkdir(exist_ok=True)
        path = safe_path(bindings, manifest["id"] + ".json")
        value = {"manifest_sha256": manifest["sha256"], **changes}
        if not self.records.exists(path) or self.records.read(path) != value:
            self.records.write(path, value)
        job_id = manifest.get("generation_id")
        if job_id and self.records.exists(self._resource("jobs", job_id)):
            self._update(job_id, **changes)
        return changes

    def _dataset_binding(self, manifest):
        path = safe_path(self.root / "dataset-bindings", manifest["id"] + ".json")
        if not self.records.exists(path):
            return {}
        value = self.records.read(path)
        if value.get("manifest_sha256") != manifest["sha256"]:
            return {}
        return {key: value[key] for key in ("data_asset_binding", "data_asset_registration_error")}

    @staticmethod
    def _completion_status(manifest, completion):
        if completion["interrupted"]:
            return "interrupted"
        if manifest and manifest["status"] == "READY" and not completion["error"] and completion["worker_returncode"] == 0:
            return "succeeded"
        return "partial" if manifest and manifest["accepted_episodes"] else "failed"

    def close(self):
        self._catalog_snapshot.close()
        self.stop.set()
        for _ in self.threads:
            self.queue.put(None)
        with self.lock:
            processes = list(self.processes.values())
        for process in processes:
            self.manager.terminate(process)
        if self.dispatch_pool is not None:
            self.dispatch_pool.close()
        # Failed termination/receipt verification retains the attempt even if
        # its dispatcher already returned. Retry only cleanup, never execution.
        # One lease still held by a helper must not skip the others or leave
        # jobs looking active; it stays recorded and the first error is raised.
        errors = []
        for job_id, lease in tuple(self.capacity_leases.items()):
            try:
                self._reap_capacity(job_id, self.processes.get(job_id), lease, 'interrupted')
            except BaseException as exc:
                errors.append(exc)
        with self.lock:
            from local_platform.persistence.business_queue import detaching
            if not detaching(getattr(self.manager, "compute_lock", None)):
                for job in self.list_jobs()["items"]:
                    if job["status"] not in TERMINAL:
                        self._update(job["id"], status="interrupted", finished_at=now(), error="控制服务已停止。")
            self.thread = None
            self.threads = []
            self.dispatch_pool = None
        if errors:
            raise errors[0]
        self.records.close()

    def _resource(self, kind, resource_id):
        if not isinstance(resource_id, str) or not resource_id or Path(resource_id).name != resource_id or resource_id in {".", ".."}:
            raise HTTPException(404, "资源不存在")
        return safe_path(self.root / kind, resource_id + ".json")

    def _job_dir(self, job_id):
        self._resource("jobs", job_id)
        return safe_path(self.root / "outputs", job_id)

    def _load(self, kind, resource_id):
        path = self._resource(kind, resource_id)
        if not self.records.exists(path):
            raise HTTPException(404, "资源不存在")
        return self.records.read(path)

    def plan(self, plan_id):
        return self._load("plans", plan_id)

    def archive_plan(self, plan_id):
        """Disable future submissions while retaining plans, jobs and datasets."""
        with self.lock, self.records.transaction():
            self.plan(plan_id)
            if any(job["plan_id"] == plan_id and (job["status"] not in TERMINAL or job["id"] in self.processes)
                   for job in self.list_jobs()["items"]):
                raise HTTPException(409, "生成计划仍有活动作业，暂不能归档")
            path = self.root / "archived-plans.json"
            archived = self.records.read(path) if self.records.exists(path) else {}
            archived.setdefault(plan_id, now())
            self.records.write(path, archived)
            if self.dataset_assets is not None:
                self.dataset_assets.release_archived_plan_references(plan_id)
            return {"plan_id": plan_id, "archived": True,
                    "preserved": "计划审计记录、作业与数据集的独立资源保护引用"}

    def job(self, job_id):
        return self._load("jobs", job_id)

    def list_jobs(self):
        with self.lock:
            values = [self.records.read(path) for path in self.records.paths("jobs")]
        return {"items": sorted(values, key=lambda v: v["created_at"], reverse=True)}

    def job_summaries(self):
        fields = ('id', 'recipe_id', 'status', 'created_at', 'accepted_episodes', 'requested_episodes', 'dataset_id')
        rows = []
        for path in self.records.paths("jobs"):
            def summary():
                job = self.records.read(path)
                return {key: job.get(key) for key in fields}
            try:
                rows.append(self._job_options.get((path, self.records.stamp(path)), summary))
            except FileNotFoundError:
                continue
        return rows

    def _update(self, job_id, **changes):
        with self.lock, self.records.transaction():
            value = self.job(job_id)
            if all(value.get(key) == item for key, item in changes.items()):
                return value
            value.update(changes)
            self.records.write(self._resource("jobs", job_id), value)
            return value

    def _idempotent(self, operation, key, request):
        if key is None:
            return None
        if not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        path = self.root / "keys" / (hashlib.sha256((operation + ":" + key).encode()).hexdigest() + ".json")
        if self.records.exists(path):
            value = self.records.read(path)
            if value["request_sha256"] != digest(request):
                raise HTTPException(409, "同一幂等键不能用于不同请求")
            return value
        return {"path": str(path), "request_sha256": digest(request)}

    @staticmethod
    def _recipe_block_reason(recipe, request):
        if request.get("purpose") == "NATIVE_VALIDATION":
            return "" if recipe.get("dependencies_ready") is True else (
                recipe.get("dependency_reason") or "原生验收所需的运行环境、源码、资产或源示范尚未就绪")
        return "" if recipe.get("available") else (recipe.get("reason") or "该配方尚未完成真实生成验收")

    def create_plan(self, request, key=None, *, check_id=None, target_sha=None):
        request = GenerationRequest.model_validate(request).model_dump()
        if request["max_candidates"] < request["target_episodes"]:
            raise HTTPException(422, "候选预算不能少于目标回合数")
        cluster = getattr(self.manager, "cluster_execution", None)
        if key and check_id is None and self.plan_checks is not None:
            self.plan_checks.check_key(key, digest(request))
        def replay(previous):
            if check_id is not None:
                with self.records.transaction():
                    self.plan_checks.complete(check_id, previous["id"])
            return self.plan(previous["id"])
        with self.lock:
            previous = self._idempotent("plan", key, request)
            if previous and previous.get("id"):
                return replay(previous)
        # Local asset hashing and remote capacity waits must not block job
        # progress, logs or cancellation. Recheck the key before publication.
        recipe = (self.plan_checks.freeze(request["recipe_id"], check_id, target_sha) if check_id is not None
                  else self._current_recipe(request["recipe_id"]))
        with self.lock:
            previous = self._idempotent("plan", key, request)
            if previous and previous.get("id"):
                return replay(previous)
            if cluster is not None and recipe is not None:
                frozen = recipe["cluster"]
                profile = cluster.profile_for("cli.generation", route=frozen["route"])
                if profile.sha256 != frozen["profile_sha256"] or profile.image != frozen["image_digest"]:
                    raise HTTPException(409, "目标生成镜像或资源配置在预检期间已改变")
            if recipe is None:
                raise HTTPException(404, "生成配方不存在")
            if (request.get("recipe_target") is not None
                    and request["recipe_target"] != recipe.get("cluster", {}).get("generation_release", {}).get("target")):
                raise HTTPException(409, "所选配方的发布版本与计划不匹配，请刷新目录")
            recipe = json.loads(canonical(recipe))
            blocked = self._recipe_block_reason(recipe, request)
            reasons = [blocked] if blocked else []
            execution = recipe.get("execution", {})
            if not isinstance(execution.get("python"), str) or not Path(execution.get("python", "")).is_absolute():
                reasons.append("生成运行时没有冻结的 Python 解释器")
            budget_reason = _ppo_budget_reason(recipe, request)
            if budget_reason:
                reasons.append(budget_reason)
            source = None
            method = str(recipe.get("method", "")).upper()
            dataset_replay = method == "SOURCE_REPLAY" and recipe.get("source_kind") == "dataset"
            if method == "SOURCE_REPLAY" and not dataset_replay:
                count = len(execution.get("official_source", {}).get("episodes", []))
                if request["max_candidates"] > count:
                    reasons.append(f"官方源只有 {count} 条示范，候选预算不可超过源数量")
                else:
                    from local_platform.generation.source_replay import source_family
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
                        required = recipe.get("source_required_fields", [])
                        # Cloud source-dataset plans are explicitly blocked
                        # below until that provider has a portable input plan.
                        # Do not decode their arrays on the coordinator.
                        episodes = () if cluster is not None else iter_episodes(source["directory"])
                        for metadata, arrays in episodes:
                            missing = [name for name in required if name not in arrays]
                            if missing:
                                reasons.append("源示范缺少扩增字段：" + ", ".join(missing))
                            if dataset_replay:
                                reasons.append("本版不支持跨引擎数据集重放")
                            elif recipe.get("source_transfer_policy", "SAME_BINDING") != "VALIDATED_RETARGET":
                                provenance = metadata["provenance"]
                                for field in ("backend_id", "robot_id", "control_mode", "task_spec_sha256"):
                                    if recipe.get(field) is not None and provenance.get(field) != recipe[field]:
                                        reasons.append("源示范的 " + field + " 与 SAME_BINDING 配方不一致")
                            elif not recipe.get("retarget_adapter_id") or not recipe.get("retarget_validation_evidence"):
                                reasons.append("跨绑定扩增缺少已验证的 retarget adapter 与证据")
                    except (ValueError, OSError, KeyError) as exc:
                        reasons.append("源示范完整性检查失败：" + str(exc))
            elif request.get("source_dataset_id"):
                raise HTTPException(422, "该配方不能指定已发布源数据集")
            plan = {"schema_version": "generation-plan.v1", "id": identifier("gplan"), "created_at": now(),
                    "status": "BLOCKED" if reasons else "READY", "reasons": reasons, "request": request,
                    "recipe": recipe, "execution": execution,
                    "worker_code_sha256": recipe["cluster"]["worker_code_sha256"] if recipe.get("cluster") else code_identity()}
            if recipe.get("cluster"):
                plan.update(schema_version="generation-plan.cluster.v1", cluster=recipe["cluster"])
            if source:
                plan["source"] = source
                if recipe.get("cluster"):
                    plan["status"] = "BLOCKED"
                    plan["reasons"].append("已发布源数据集需要新的便携输入计划；本机绝对路径不可自动跨节点复用")
            plan["sha256"] = digest(plan)
            with self.records.transaction():
                previous = self._idempotent("plan", key, request)
                if previous and previous.get("id"):
                    return replay(previous)
                self.records.write(self._resource("plans", plan["id"]), plan)
                if previous:
                    self.records.write(previous["path"], {"request_sha256": previous["request_sha256"], "id": plan["id"]})
                if check_id is not None:
                    if self.plan_checks.target(request["recipe_id"])[2] != target_sha:
                        raise HTTPException(409, "生成校验期间目标镜像或输入绑定已改变")
                    self.plan_checks.complete(check_id, plan["id"])
            return plan

    def _verify_plan(self, plan):
        self._verify_plan_identity(plan)
        self._verify_plan_inputs(plan)

    def _prepare_plan_verification(self, plan):
        """Read local runtime identity now, then check mutable inputs under the job lock."""
        self._verify_plan_identity(plan)
        return partial(self._verify_plan_inputs, plan)

    def _check_plan_archive(self, plan):
        archive = self.root / "archived-plans.json"
        if self.records.exists(archive) and plan["id"] in self.records.read(archive):
            raise HTTPException(409, "生成计划已归档，请创建新计划")

    def _verify_plan_identity(self, plan):
        self._check_plan_archive(plan)
        if plan.get("sha256") != digest({k: v for k, v in plan.items() if k != "sha256"}):
            raise HTTPException(409, "生成计划摘要无效")
        if plan["status"] != "READY":
            raise HTTPException(409, "生成计划被阻止：" + "；".join(plan["reasons"]))
        cluster = getattr(self.manager, "cluster_execution", None)
        binding = plan.get("cluster")
        if cluster is not None and (plan.get("schema_version") != "generation-plan.cluster.v1" or not binding):
            raise HTTPException(409, "旧本机生成计划不可跨节点执行；请在目标镜像中新建计划")
        if cluster is None and binding:
            raise HTTPException(409, "云端生成计划不能回退到本机执行")
        budget_reason = _ppo_budget_reason(plan["recipe"], plan["request"])
        if budget_reason:
            raise HTTPException(409, budget_reason)
        if cluster is not None:
            profile = cluster.profile_for("cli.generation", route=binding["route"])
            if self.releases is not None:
                current = self.releases.resolve(plan["recipe"]["id"])
                if current["cluster"] != binding:
                    raise HTTPException(409, "版本已更新，须按当前已发布的配方与输入重新创建计划")
            else:
                if "generation_release" in binding:
                    raise HTTPException(409, "生成计划绑定的版本发布已撤回")
                if binding["profile_sha256"] != profile.sha256 or binding["image_digest"] != profile.image:
                    raise HTTPException(409, "云端生成镜像或资源profile已变化，请重新冻结计划")
                proof = cluster.executor.store.get(binding["preflight_attempt_id"])
                if proof["state"] != "succeeded" or not proof["cleanup_complete"] or proof["result_sha256"] != binding["preflight_result_sha256"]:
                    raise HTTPException(409, "云端生成预检证据不可用")
                current = plan["recipe"]
                if plan["request"].get("purpose") != "NATIVE_VALIDATION":
                    if not service_evidence(self, current["id"], current["identity_sha256"]):
                        raise HTTPException(409, "云端生成资格尚未通过当前镜像的原生运行与官方导出验收")
        else:
            current = self._current_recipe(plan["recipe"]["id"])
        if not current or self._recipe_block_reason(current, plan["request"]):
            raise HTTPException(409, "生成配方当前不可执行")
        for key in ("identity_sha256", "execution", "provider", "release", "task_id", "method", "robot_id", "control_mode",
                    "source_required_fields", "source_transfer_policy", "source_adapter", "source_kind", "sampling", "quality", "task_spec_sha256"):
            if current.get(key) != plan["recipe"].get(key):
                raise HTTPException(409, "生成配方或运行身份已改变，请重新创建计划")
        if cluster is None and plan["worker_code_sha256"] != code_identity():
            raise HTTPException(409, "生成代码已改变，请重新创建计划")

    def _verify_plan_inputs(self, plan):
        self._check_plan_archive(plan)
        if plan["recipe"].get("method") == "SOURCE_REPLAY" and plan["recipe"].get("source_kind") != "dataset":
            from local_platform.generation.source_replay import source_family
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
        verify_inputs = self._prepare_plan_verification(plan)
        with self.lock:
            previous = self._idempotent("submit", key, request)
            if previous and previous.get("id"):
                return self.job(previous["id"])
            verify_inputs()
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
                if any(not v.get("retry_of") for v in self.records.jobs_for_plan(plan_id)):
                    raise HTTPException(409, "此计划已执行；请查看原作业或显式重试")
            job_id = identifier("gen")
            job = {"id": job_id, "plan_id": plan_id, "recipe_id": plan["recipe"]["id"], "status": "queued",
                   "purpose": plan["request"].get("purpose", "DATASET"),
                   "created_at": now(), "started_at": None, "finished_at": None,
                   "requested_episodes": plan["request"]["target_episodes"], **self._counts([]), "dataset_id": None,
                   "error": None, "stopped_reason": None, "retry_of": retry_of,
                   "lineage_id": parent["lineage_id"] if parent else job_id}
            directory = self._job_dir(job_id)
            from contextlib import nullcontext
            from local_platform.persistence.business_queue import for_capacity
            durable = for_capacity(getattr(self.manager, "compute_lock", None))
            with durable.reserve("domain:generation", job_id) if durable else nullcontext():
                directory.mkdir(parents=True)
                try:
                    candidates = []
                    inherited = {}
                    if parent:
                        if self.domain_files is not None:
                            self.domain_files.hydrate(self._job_dir(parent["id"]), tree=True)
                        candidates = self._candidates(parent["id"])
                        for candidate in candidates:
                            if candidate["status"] == "accepted":
                                portable = plan.get("cluster") is not None
                                if portable:
                                    from local_platform.cluster_execution.artifacts import file_identity
                                    metadata = read_json(safe_path(self._job_dir(parent["id"]), candidate["episode_path"]))
                                    if metadata.get("sha256") != digest({key: value for key, value in metadata.items() if key != "sha256"}):
                                        raise ValueError("Cloud retry candidate metadata digest changed")
                                else:
                                    metadata, _ = read_episode(self._job_dir(parent["id"]), candidate["episode_path"])
                                for name in (candidate["episode_path"], metadata["array_file"]):
                                    destination = safe_path(directory, name)
                                    destination.parent.mkdir(parents=True, exist_ok=True)
                                    source = safe_path(self._job_dir(parent["id"]), name)
                                    if portable:
                                        expected = ({"sha256": metadata["array_sha256"], "size_bytes": metadata["size_bytes"]}
                                                    if name == metadata["array_file"] else file_identity(source))
                                        if file_identity(source) != expected:
                                            raise ValueError("Cloud retry candidate bytes changed")
                                    if self.domain_files is not None:
                                        inherited[name] = file_digest(source)
                                    shutil.copyfile(source, destination)
                                    if portable and (file_identity(source) != expected or file_identity(destination) != expected):
                                        raise ValueError("Cloud retry candidate changed during copying")
                        job.update(self._counts(candidates))
                    with self.records.transaction():
                        previous = self._idempotent("submit", key, request)
                        if previous and previous.get("id"):
                            existing = self.job(previous["id"])
                        else:
                            existing = None
                            self._check_plan_archive(plan)
                            if any(row.get("retry_of") == retry_of for row in self.records.jobs_for_plan(plan_id)):
                                raise HTTPException(409, "该计划或重试已有作业，请查看原作业")
                            self._save_candidates(job_id, directory, candidates)
                            self.records.write(self._resource("jobs", job_id), job)
                            for member, checksum in inherited.items():
                                self.records.database.db.execute("SELECT inherit_generation_member(%s,%s,%s,%s)",
                                    (job_id, parent["id"], member, checksum))
                            if previous:
                                self.records.write(previous["path"], {"request_sha256": previous["request_sha256"], "id": job_id})
                except BaseException:
                    # A connection loss can follow a successful COMMIT. Keep staged
                    # candidates unless we positively know that this job did not commit.
                    if not self.records.exists(self._resource("jobs", job_id)):
                        shutil.rmtree(directory)
                    raise
                if existing is not None:
                    shutil.rmtree(directory)
                    return existing
                self.log(job_id, "生成计划已冻结，等待计算资源。")
                notify_submission(self.queue, job_id, getattr(self.manager, "compute_lock", None))
                return job

    @staticmethod
    def _counts(candidates):
        return candidate_counts(candidates)

    def _save_candidates(self, job_id, directory, candidates):
        if self.domain_files is None:
            atomic_json(directory / "candidates.json", candidates)
        else:
            self.records.write(self._resource("job-candidates", job_id), candidates)

    def _candidates(self, job_id):
        path = self._job_dir(job_id) / "candidates.json"
        if self.domain_files is not None:
            record = self._resource("job-candidates", job_id)
            if self.records.exists(record):
                return self.records.read(record, max_bytes=64 * 1024**2)
            if not self.domain_files.hydrate(path):
                return []
        return read_json(path, max_bytes=64 * 1024**2) if path.exists() else []

    def _candidate(self, job_id, report):
        with self.lock:
            plan = self.plan(self.job(job_id)["plan_id"])
            report = dict(report)
            if type(report.get("index")) is not int or not 0 <= report["index"] < plan["request"]["max_candidates"]:
                raise ValueError("Provider candidate index exceeds its frozen budget")
            if report.get("candidate_id") != "candidate-" + format(report["index"], "06d"):
                raise ValueError("Candidate identity differs from its stable index")
            valid_statuses = {"accepted", "rejected"}
            if report.get("status") not in valid_statuses or type(report.get("seed")) is not int:
                raise ValueError("Provider candidate report is incomplete")
            candidates = self._candidates(job_id)
            previous = next((v for v in candidates if v["index"] == report["index"]), None)
            if previous:
                if previous == report or (previous.get("reason") == "byte_budget" and previous["seed"] == report["seed"]):
                    return previous
                raise ValueError("Completed candidate cannot be changed or re-published")
            if report["status"] == "accepted":
                if plan.get("cluster"):
                    # The remote publication worker performs array validation;
                    # this coordinator handles only its bounded metadata ledger.
                    metadata = read_json(safe_path(self._job_dir(job_id), report["episode_path"]))
                else:
                    metadata, _ = read_episode(self._job_dir(job_id), report["episode_path"], max_bytes=min(plan["request"]["max_bytes"], MAX_BYTES))
                if metadata["candidate_id"] != report["candidate_id"] or metadata["quality"].get("accepted") is not True or metadata["quality"].get("native_success") is not True:
                    raise ValueError("Accepted candidate lacks complete quality evidence")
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
            self._save_candidates(job_id, self._job_dir(job_id), candidates)
            self._update(job_id, **self._counts(candidates))
            return report

    def log(self, job_id, message, level="info"):
        if self.journal is not None:
            return self.journal.append(self._job_dir(job_id), now(), level, message)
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

    def logs(self, job_id, cursor=0, *, tail=None):
        self.job(job_id)
        if self.journal is not None:
            return self.journal.read(self._job_dir(job_id), cursor, tail=tail)
        path = self._job_dir(job_id) / "logs.jsonl"
        selected = []
        with self.lock:
            if path.exists():
                with path.open("rb") as stream:
                    # Append order is cursor order. Only decode the requested window.
                    lines = stream if tail is None else _log_tail(stream, tail)
                    for line in lines:
                        record = json.loads(line)
                        if record["cursor"] > cursor:
                            selected.append(record)
                            if len(selected) == 2000:
                                break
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

    def _dispatch_one(self, job_id):
        with self.lock:
            if job_id in self.executing or self.job(job_id)["status"] != "queued":
                return
            self.executing.add(job_id)
        try:
            self._execute(job_id)
        except Exception as exc:
            self.manager.compute_lock.assert_owner()
            self.log(job_id, str(exc), "error")
            with self.lock:
                if self.job(job_id)["status"] not in TERMINAL:
                    self._update(job_id, status="failed", finished_at=now(), error=str(exc))
        finally:
            with self.lock:
                self.executing.discard(job_id)

    def _assert_capacity(self, job_id):
        lease = self.capacity_leases.get(job_id)
        if lease is not None:
            lease.assert_current()

    def _execute(self, job_id):
        if getattr(self.manager, "cluster_execution", None) is not None:
            return self._execute_cluster(job_id)
        with self.lock:
            if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                return
            plan = self.plan(self.job(job_id)["plan_id"])
        verify_inputs = self._prepare_plan_verification(plan)
        with self.lock:
            if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                return
            verify_inputs()
            mode = provider_resource_mode(plan["recipe"]["provider"])
        capacity = self.manager.compute_lock
        capacity_lease = capacity.claim("generation", job_id, mode=mode, workload="execution",
            cancel=lambda: self.stop.is_set() or self.job(job_id)["status"] != "queued")
        if capacity_lease is None:
            return
        self.capacity_leases[job_id] = capacity_lease
        process = None
        outcome = "failed"
        try:
            plan = self.plan(self.job(job_id)["plan_id"])
            verify_inputs = self._prepare_plan_verification(plan)
            with self.lock:
                self._assert_capacity(job_id)
                if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                    return
                verify_inputs()
                directory = self._job_dir(job_id)
                candidates = self._candidates(job_id)
                spec = dict(plan, runtime_job_id=job_id,
                            resume={"completed_indices": [v["index"] for v in candidates], "accepted_episodes": self._counts(candidates)["accepted_episodes"]})
                atomic_json(directory / "spec.json", spec)
                env = allowed_environment()
                env.update(PYTHONUNBUFFERED="1", MUJOCO_GL="egl", OMNI_KIT_ACCEPT_EULA="YES")
                for field in ("software_renderer", "software_rendering"):
                    if field in plan["execution"]:
                        # Select frozen GL loader paths before this interpreter starts.
                        env.update(plan["execution"][field]["environment"])
                env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
                env = capacity_lease.child_environment(env)
                pass_fds = capacity_lease.pass_fds
                process = SupervisedProcess([plan["execution"]["python"], "-u", str(WORKER_SCRIPT), "--spec", str(directory / "spec.json"), "--output-dir", str(directory)],
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=ROOT, env=env,
                                           text=True, encoding="utf-8", errors="replace", start_new_session=True,
                                           pass_fds=pass_fds, receipt_path=directory / 'worker-cleanup.json',
                                           started=lambda child: self.processes.__setitem__(job_id, child))
                self.processes[job_id] = process
                self._update(job_id, status="running", started_at=now(), execution_capacity={
                    "mode": capacity_lease.mode,
                    "gpu_uuid": capacity_lease.gpu_uuid,
                    "cpu_slots": capacity_lease.cpu_slots,
                    "lease_id": capacity_lease.id,
                    "fencing_token": capacity_lease.fencing_token,
                    "renderer": "provider_default"})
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
                completion = {"plan_sha256": plan["sha256"], "worker_returncode": code,
                              "counts": self._counts(self._candidates(job_id)), "error": error,
                              "interrupted": self.stop.is_set(),
                              "stopped_reason": stop_reason or result.get("stopped_reason") or "completed"}
                # Persist execution outcome before the publication rename. A crash
                # must not turn valid data from a failed worker into a successful job.
                atomic_json(directory / "completion.json", completion)
                self._assert_capacity(job_id)
                manifest = self._publish_job(job_id, plan)
                status = self._finish_job(job_id, manifest, completion)
                outcome = {"succeeded": "completed", "partial": "completed", "cancelled": "cancelled", "interrupted": "interrupted"}.get(status, "failed")
            finally:
                self.manager.terminate(process)
                if process.stdout:
                    process.stdout.close()
                thread.join(timeout=2)
        finally:
            self._reap_capacity(job_id, process, capacity_lease, outcome)

    def _reap_capacity(self, job_id, process, lease, outcome):
        # A supervisor can die after its target closed inherited FDs. The
        # receipt, not FD availability alone, proves its descendants exited.
        process = process if process is not None else self.processes.get(job_id)
        if process is not None:
            self.manager.terminate(process)
            process.wait(timeout=10)
            if process.stdout:
                process.stdout.close()
        self._release_capacity(job_id, lease, outcome)
        with self.lock:
            self.capacity_leases.pop(job_id, None)
            self.processes.pop(job_id, None)

    def _execute_cluster(self, job_id):
        from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
        cluster = self.manager.cluster_execution
        runner = RemoteWorkerRunner(cluster)
        with self.lock:
            if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                return
            plan = self.plan(self.job(job_id)["plan_id"])
        verify_inputs = self._prepare_plan_verification(plan)
        with self.lock:
            if self.stop.is_set() or self.job(job_id)["status"] != "queued":
                return
            verify_inputs()
            directory = self._job_dir(job_id)
            directory.mkdir(parents=True, exist_ok=True)
            if self.domain_files is not None:
                self.domain_files.hydrate(directory, tree=True)
            candidates = self._candidates(job_id)
            spec = dict(plan, runtime_job_id=job_id,
                        resume={"completed_indices": [row["index"] for row in candidates],
                                "accepted_episodes": self._counts(candidates)["accepted_episodes"]})
            atomic_json(directory / "spec.json", spec)
            self._update(job_id, status="running", started_at=now(), execution_backend="kubernetes")
        cancelled = lambda: self.stop.is_set() or self.job(job_id)["status"] == "cancelled"
        attempts = [row for row in cluster.executor.store.list() if row["scope"] == "generation" and row["run_id"] == job_id]
        if attempts:
            attempt = max(attempts, key=lambda row: row["fencing_token"])
            handle = RemoteHandle(runner, attempt)
        else:
            invocation = {"arguments": ["--spec", {"$input": "plan.json"}, "--output-dir", {"$output": "result"}]}
            if "generation_release" in plan["cluster"]:
                invocation["generation_release"] = plan["cluster"]["generation_release"]
            handle = runner.begin("generation", job_id, "cli.generation", invocation,
                inputs={"plan.json": canonical(spec)}, route=plan["cluster"]["route"])
        self._update(job_id, remote_attempt_id=handle.attempt_id)
        verified = handle.wait(cancelled=cancelled, allow_failure=True)
        self.capacity_leases[job_id] = verified
        try:
            for row in verified.manifest["files"]:
                if row["path"].startswith("result/"):
                    verified.copy_file(row["path"], directory / row["path"].removeprefix("result/"))
            names = {row["path"] for row in verified.manifest["files"]}
            if "result/provider-result.json" in names:
                report = verified.json("result/provider-result.json", max_bytes=64 * 1024**2)
            else:
                records = []
                if "worker.log" in names:
                    for line in verified.path("worker.log").read_text(errors="replace").splitlines():
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(event, dict) and event.get("type") == "candidate":
                            records.append({key: value for key, value in event.items() if key != "type"})
                report = {"candidates": records, "stopped_reason": "worker_report_missing"}
            for candidate in report["candidates"]:
                self._assert_capacity(job_id)
                self._candidate(job_id, candidate)
            succeeded = verified.result.get("status") == "succeeded"
            completion = {"plan_sha256": plan["sha256"], "worker_returncode": 0 if succeeded else 1,
                "counts": self._counts(self._candidates(job_id)), "error": verified.result.get("error"), "interrupted": self.stop.is_set(),
                "stopped_reason": report.get("stopped_reason") or "completed",
                "remote_attempt_id": handle.attempt_id, "pod_uid": verified.attempt["pod_uid"]}
            atomic_json(directory / "completion.json", completion)
            if self.domain_files is not None:
                self.records.write(self._resource("job-completions", job_id), completion)
            manifest = self._publish_job(job_id, plan)
            self._finish_job(job_id, manifest, completion)
            handle.cleanup_inputs()
        finally:
            self.capacity_leases.pop(job_id, None)
            verified.close()

    def _finish_job(self, job_id, manifest, completion):
        with self.lock:
            job = self.job(job_id)
            changes = {"dataset_id": manifest["id"] if manifest else None}
            if job["status"] != "cancelled":
                changes.update(status=self._completion_status(manifest, completion),
                               stopped_reason=completion["stopped_reason"],
                               finished_at=now(), error=completion["error"])
            self._assert_capacity(job_id)
            return self._update(job_id, **changes)["status"]

    def _release_capacity(self, job_id, lease, outcome):
        from local_platform.execution_capacity import InheritedLeaseBusy
        waiting = False
        while True:
            try:
                lease.release(outcome=outcome)
                return
            except InheritedLeaseBusy:
                if not waiting:
                    self.log(job_id, "原生进程组已退出，等待继承容量锁的辅助进程结束。")
                    waiting = True
                # No control lock is held while waiting; retain ownership until
                # every inherited descriptor is gone, as in evaluation cleanup.
                if self.stop.wait(.2):
                    raise

    def _families(self):
        path = self.root / "source-families.json"
        return self.records.read(path, max_bytes=64 * 1024**2) if self.records.exists(path) else {}

    def _family_aliases(self):
        path = self.root / "source-family-aliases.json"
        return self.records.read(path, max_bytes=64 * 1024**2) if self.records.exists(path) else {}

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
        if getattr(getattr(self, "manager", None), "cluster_execution", None) is not None:
            return self._publish_cluster_job(job_id, plan)
        if plan.get("resource_binding"):
            raise ValueError("自定义资源合成已退役，不能恢复发布；已有产物保留")
        candidates = self._candidates(job_id)
        accepted = [v for v in candidates if v["status"] == "accepted"]
        directory = self._job_dir(job_id)
        publication = directory / "publication"
        publication.mkdir(exist_ok=True)
        paths = []
        families = {}
        aliases = self._family_aliases()
        official_mimicgen = _official_mimicgen_lineage(plan["recipe"])
        for candidate in accepted:
            metadata, arrays = read_episode(directory, candidate["episode_path"])
            if official_mimicgen:
                family = official_mimicgen.validate_episode(plan, metadata)
                lineage = official_mimicgen.families(plan)
                # Reserve the entire pool, including sources not picked in this episode.
                for owner in [family, *lineage["source_families"].values()]:
                    families[owner] = plan["request"]["split"]
            elif plan.get("source"):
                sources = plan["source"]["manifest"]["episodes"]
                family = metadata.get("source_family_id")
                if plan["recipe"].get("source_kind") == "dataset":
                    raise ValueError("跨引擎数据集重放已退役，不能恢复发布")
                if family not in {v["source_family_id"] for v in sources}:
                    raise ValueError("Augmented episode lost its source family")
            elif plan["recipe"].get("method") == "SOURCE_REPLAY":
                from local_platform.generation.source_replay import selected_episode, source_family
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
            if official_mimicgen:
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
                    **self._counts(candidates),
                    "quality_origin": "native_generation", "format_verified": True, "native_success_verified": True,
                    "purpose": plan["request"].get("purpose", "DATASET")}
        with self.lock:
            self._assert_capacity(job_id)
            families = self._merge_families(families)
            aliases = self._merge_aliases(aliases)
            if self.dataset_assets is not None:
                self.dataset_assets.reserve_families(families)
            # Reserve lineage before publishing. A crash can retain a reservation,
            # but can never make an already-published family's split disappear.
            self.records.write(self.root / "source-families.json", families)
            self.records.write(self.root / "source-family-aliases.json", aliases)
            result = publish_dataset(publication, self.datasets, manifest, paths, max_bytes=plan["request"]["max_bytes"])
        self._link_dataset(result)
        return result

    def _publish_cluster_job(self, job_id, plan):
        from local_platform.cluster_execution.runner import RemoteWorkerRunner, stage_tree
        cluster = self.manager.cluster_execution
        profile = cluster.profile_for("generation.publish", route="dataset_publication")
        job = self.job(job_id)
        jobs = {job_id: job}
        if job.get("retry_of"):
            jobs[job["retry_of"]] = self.job(job["retry_of"])
        document = {"schema": "cluster-generation-publication.v1",
            "cluster": {"image_digest": profile.image, "profile_sha256": profile.sha256},
            "job_id": job_id, "jobs": jobs, "plan": plan, "candidates": self._candidates(job_id),
            "families": self._families(), "aliases": self._family_aliases()}
        inputs = stage_tree(self._job_dir(job_id), "job")
        inputs["publication.json"] = canonical(document)
        result = RemoteWorkerRunner(cluster).run("dataset_publication", identifier("publication"), "generation.publish",
            {"document": {"$input": "publication.json"}, "job_directory": {"$input": "job"}},
            inputs=inputs, route="dataset_publication",
            cancelled=self.stop.is_set)
        with result:
            value = result.result
            manifest = value["manifest"]
            if (manifest["id"] != "dataset-" + job_id or manifest.get("generation_id") != job_id
                    or manifest.get("plan_sha256") != plan["sha256"]):
                raise ValueError("Remote publication belongs to another frozen generation")
            with self.lock:
                self._assert_capacity(job_id)
                result.assert_current()
                families = self._merge_families(value["families"])
                aliases = self._merge_aliases(value["aliases"])
                if self.dataset_assets is not None:
                    self.dataset_assets.reserve_families(families)
                self.records.write(self.root / "source-families.json", families)
                self.records.write(self.root / "source-family-aliases.json", aliases)
                destination = self.datasets / manifest["id"]
                if destination.exists():
                    if read_manifest(destination) != manifest:
                        raise ValueError("Existing dataset differs from its verified remote publication")
                    result.verify_tree(value["dataset_prefix"], destination)
                else:
                    result.copy_tree(value["dataset_prefix"], destination)
            self._link_dataset(manifest)
            result.handle.cleanup_inputs()
            return manifest

    def _dataset_path(self, dataset_id):
        if not isinstance(dataset_id, str) or Path(dataset_id).name != dataset_id or dataset_id in {".", ".."}:
            raise HTTPException(404, "数据集不存在")
        return safe_path(self.datasets, dataset_id)

    def dataset_directory(self, dataset_id, *, manifest_only=False, inspected_files=None):
        directory = self._dataset_path(dataset_id)
        if self.domain_files is not None:
            if inspected_files is not None:
                self.domain_files.hydrate_inventory(directory, inspected_files)
            else:
                if not self.domain_files.hydrate(directory / "manifest.json"):
                    raise HTTPException(404, "数据集不存在")
                if not manifest_only:
                    self.domain_files.hydrate(directory, tree=True)
        if not (directory / "manifest.json").is_file():
            raise HTTPException(404, "数据集不存在")
        return directory

    def dataset(self, dataset_id):
        directory = self.dataset_directory(dataset_id, manifest_only=True)
        try:
            return read_manifest(directory)
        except ValueError as exc:
            raise HTTPException(409, f"数据集 {dataset_id} 的清单损坏或校验失败，请核对数据集文件") from exc

    def dataset_view(self, dataset_id):
        manifest = self.dataset(dataset_id)
        method = DatasetProvenance(self).trajectory_method(manifest)
        return {**manifest, **self._dataset_binding(manifest), **({"trajectory_method": method} if method else {})}

    def _dataset_manifests(self):
        if self.domain_files is not None:
            return self.domain_files.manifests("datasets", "manifest.json")
        return (p for p in self.datasets.glob("*/manifest.json") if not p.parent.name.startswith("."))

    def list_datasets(self, *, skip_invalid=False):
        values, invalid_ids = [], []
        for path in self._dataset_manifests():
            try:
                values.append(read_manifest(path.parent))
            except (FileNotFoundError, ValueError) as exc:
                # Deletion and retention must see every possible reference.
                if not skip_invalid:
                    raise HTTPException(409, f"无法读取数据集 {path.parent.name} 的清单，无法核对全部引用") from exc
                invalid_ids.append(path.parent.name)
        return {"items": sorted(values, key=lambda v: v["created_at"], reverse=True),
                "invalid_dataset_ids": sorted(invalid_ids)}

    def list_dataset_views(self):
        page = self.list_datasets(skip_invalid=True)
        return {**page, "items": [{**value, **self._dataset_binding(value)} for value in page["items"]]}

    def source_datasets(self, task_id, page, page_size):
        def option(path):
            manifest = read_manifest(path.parent)
            if manifest['status'] == 'READY' and manifest['split'] in {'TRAIN', 'DEV'}:
                return {key: manifest[key] for key in ('id', 'task_id', 'split', 'accepted_episodes', 'created_at')}
            return None

        rows, invalid_ids = [], []
        for path in self._dataset_manifests():
            if path.parent.name.startswith('.'):
                continue
            try:
                row = self._source_options.get((path, file_stamp(path)), lambda: option(path))
            except (FileNotFoundError, ValueError):
                invalid_ids.append(path.parent.name)
                continue
            if row and row['task_id'] == task_id:
                rows.append(row)
        rows.sort(key=lambda row: (row['created_at'], row['id']), reverse=True)
        start = (page - 1) * page_size
        return {'items': rows[start:start + page_size], 'pages': (len(rows) + page_size - 1) // page_size,
                'invalid_dataset_ids': sorted(invalid_ids)}

    @contextmanager
    def _dataset_source(self, dataset_id, *, download):
        """Hold the read lease until the caller finishes validating its result."""
        cluster = getattr(self.manager, "cluster_execution", None)
        if cluster is not None and self.domain_files is not None:
            from .download_sources import worker_source
            with worker_source(self, dataset_id, download=download) as source:
                yield source
            return
        with self._export_lease(dataset_id) as directory:
            source = directory
            if cluster is not None:
                from local_platform.cluster_execution.runner import stage_tree
                source = stage_tree(directory, "dataset")
            yield source, lambda: self.dataset(dataset_id)["sha256"]

    def download(self, dataset_id, *, streaming=False):
        cluster = getattr(self.manager, "cluster_execution", None)
        with self._dataset_source(dataset_id, download=True) as (source, _):
            if cluster is not None:
                from local_platform.cluster_execution.runner import RemoteWorkerRunner
                exports = self.root / "exports"
                result = RemoteWorkerRunner(cluster).run("dataset_download", identifier("download"),
                    "cli.dataset_transfer", {"request": {"operation": "download", "directory": {"$input": "dataset"},
                        "output": {"$output": "dataset.zip"}}, "result_path": {"$output": "result.json"}},
                    inputs=source, route="dataset_download", cancelled=self.stop.is_set)
                if self.domain_files is not None and streaming:
                    try:
                        result.assert_current()
                        result.handle.cleanup_inputs()
                        row = result.file_row("dataset.zip")
                        return result.chunks("dataset.zip"), row
                    except BaseException:
                        result.close()
                        raise
                temporary = exports / (identifier("download") + ".zip")
                try:
                    exports.mkdir(exist_ok=True)
                    result.copy_file("dataset.zip", temporary)
                    result.assert_current()
                    path = exports / (dataset_id + ".zip")
                    temporary.replace(path)
                    result.handle.cleanup_inputs()
                    return path
                finally:
                    temporary.unlink(missing_ok=True)
                    result.close()
            exports = self.root / "exports"
            exports.mkdir(exist_ok=True)
            path = exports / (dataset_id + ".zip")
            export_id = identifier("download")
            lease = self.manager.compute_lock.claim("dataset_download", export_id, mode="cpu_shared", cancel=self.stop)
            if lease is None:
                raise HTTPException(503, "下载准备已取消或执行资源池正在停止接单")
            temporary = exports / (export_id + ".zip")
            try:
                with lease:
                    export_dataset(source, temporary)
                    lease.assert_current()
                    temporary.replace(path)
                return path
            finally:
                temporary.unlink(missing_ok=True)

    def import_invocation(self, import_id, *, preview=False):
        request = {"operation": "import", "archive": {"$input": "archive.zip"},
                   "output": {"$output": "data"}, "import_id": import_id,
                   "families": self._families(), "aliases": self._family_aliases()}
        if preview:
            request["initial_preview"] = True
        return {"request": request, "result_path": {"$output": "result.json"}}

    def import_worker_request(self, import_id, *, include_preview):
        cluster = self.manager.cluster_execution
        handler = "cli.dataset_transfer"
        profile = cluster.profile_for(handler, route="dataset_import")
        invocation = self.import_invocation(import_id, preview=include_preview and "dataset.preview" in profile.handlers)
        if self.dataset_assets is not None and "dataset.import_inspected" in profile.handlers and "dataset.inspect" in profile.handlers:
            inspector = cluster.profile_for("dataset.inspect", route="dataset_inspection")
            if inspector.id == profile.id and inspector.sha256 == profile.sha256:
                from local_platform.data_assets.dataset_inspection import code_identity

                handler = "dataset.import_inspected"
                invocation["request"].update(operation="import_inspected", inspection_sha256=code_identity())
        return profile, handler, invocation

    def publish_import(self, result, archive_sha256):
        value = result.result["value"]
        manifest = value["manifest"]
        if manifest.get("source_archive_sha256") != archive_sha256:
            raise ValueError("Remote import belongs to different input bytes")
        inspection_receipt = None
        if result.attempt["envelope"].get("handler") == "dataset.import_inspected":
            if self.dataset_assets is None:
                raise ValueError("This import requires its registered dataset inspection")
            inspection_receipt = self.dataset_assets.import_inspection_receipt(result, manifest)
        destination = safe_path(self.datasets, manifest["id"])
        prefix = "data/datasets/" + manifest["id"]
        with self.lock:
            result.assert_current()
            if self.dataset_assets is not None:
                self.dataset_assets.reserve_families(value["families"])
            with self.records.transaction():
                families = self._merge_families(value["families"])
                aliases = self._merge_aliases(value["aliases"])
                self.records.write(self.root / "source-families.json", families)
                self.records.write(self.root / "source-family-aliases.json", aliases)
            if destination.exists():
                if self.domain_files is not None:
                    self.domain_files.hydrate(destination, tree=True)
                result.verify_tree(prefix, destination)
            else:
                result.copy_tree(prefix, destination)
        binding = self._link_dataset(manifest, inspection_receipt=inspection_receipt)
        return {**manifest, **binding}

    def import_archive(self, archive, key=None):
        if key is None:
            return self._run_import(archive, identifier("import"))
        if not 1 <= len(key) <= 128:
            raise HTTPException(422, "导入幂等键须为 1 至 128 个字符")
        checksum = file_digest(archive)
        key_hash = hashlib.sha256(("sync-import:" + key).encode()).hexdigest()
        import_id = "import-" + key_hash
        dataset_id = self._import_dataset_id(import_id)
        with self.records.import_key(key_hash) as check:
            receipt = self._idempotent("dataset-import", key, checksum)
            if "id" in receipt:
                return self.dataset_view(receipt["id"])
            # A process may have published the directory before saving its receipt.
            try:
                manifest = self.dataset(dataset_id)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                result = self._run_import(archive, import_id, check, keyed=True)
            else:
                if manifest.get("source_archive_sha256") != checksum:
                    raise HTTPException(409, "同一导入幂等键已用于另一份 ZIP")
                binding = self._dataset_binding(manifest) or self._link_dataset(manifest)
                result = {**manifest, **binding}
            if check:
                check()
            self.records.write(receipt["path"], {"request_sha256": receipt["request_sha256"], "id": result["id"]})
            return result

    @staticmethod
    def _import_dataset_id(import_id):
        return "dataset-" + hashlib.sha256(import_id.encode()).hexdigest()[:32]

    @staticmethod
    def inspected_import_source(request):
        """A keyed synchronous retry has a fresh task but must keep its original dataset ID."""
        if "logical_import_id" not in request:
            return request["import_id"]
        logical, dispatch = request["logical_import_id"], request.get("import_id")
        if (request.get("operation") != "import_inspected" or "initial_preview" in request
                or not isinstance(logical, str) or not re.fullmatch(r"import-[0-9a-f]{64}", logical)
                or not isinstance(dispatch, str) or not re.fullmatch(r"import-[0-9a-f]{20}", dispatch)):
            raise ValueError("Invalid keyed inspection identity")
        return logical

    def _run_import(self, archive, import_id, check=None, *, keyed=False):
        """Validate untrusted ZIP/NPZ in a separate bounded CPU process."""
        if getattr(self.manager, "cluster_execution", None) is not None:
            from local_platform.cluster_execution.runner import RemoteWorkerRunner
            profile, handler, invocation = self.import_worker_request(import_id, include_preview=False)
            run_id = identifier("import") if keyed else import_id
            if keyed and handler == "dataset.import_inspected":
                invocation["request"].update(import_id=run_id, logical_import_id=import_id)
            result = RemoteWorkerRunner(self.manager.cluster_execution).run("dataset_import", run_id,
                handler, invocation, inputs={"archive.zip": Path(archive)}, profile=profile, cancelled=self.stop.is_set)
            try:
                if check:
                    check()
                if handler == "dataset.import_inspected":
                    attempt = result.attempt
                    if (attempt["run_id"] != run_id or attempt["envelope"]["handler"] != handler
                            or attempt["envelope"]["payload"]["invocation"]["request"] != invocation["request"]
                            or result.result["value"]["manifest"]["id"] != self._import_dataset_id(import_id)):
                        raise ValueError("Inspection result belongs to a different synchronous import")
                return self.publish_import(result, file_digest(archive))
            finally:
                try:
                    result.handle.cleanup_inputs()
                finally:
                    result.close()
        lease = self.manager.compute_lock.claim("dataset_import", import_id, mode="cpu_shared", cancel=self.stop)
        if lease is None:
            raise HTTPException(503, "导入已取消或执行资源池正在停止接单")
        with lease:
            return self._import_archive(archive, import_id, lease, check)

    def _import_archive(self, archive, import_id, lease, check=None):
        staging = self.root / "imports" / identifier("import")
        staging.parent.mkdir(exist_ok=True)
        environment = allowed_environment()
        environment["PYTHONPATH"] = str(ROOT) + os.pathsep + environment.get("PYTHONPATH", "")
        environment = lease.child_environment(environment)
        try:
            completed = subprocess.run([sys.executable, str(WORKER_SCRIPT), "--import-archive", str(archive), "--output-dir", str(staging), "--max-bytes", str(MAX_BYTES)],
                                       capture_output=True, text=True, env=environment, cwd=ROOT, timeout=45,
                                       pass_fds=lease.pass_fds)
            if completed.returncode:
                raise HTTPException(422, "导入文件未通过独立校验：" + completed.stdout[-1500:])
            archive_sha256 = file_digest(archive)
            original = read_manifest(staging)
            normalized = staging / "normalized"
            normalized.mkdir()
            paths, families = [], {}
            aliases = self._family_aliases()
            splits = set()
            for index, (metadata, arrays) in enumerate(iter_episodes(staging)):
                fingerprint = source_fingerprint(metadata, arrays)
                # Keep declared lineage independently of byte identity. Neither
                # renaming a family nor changing arrays can erase the other key.
                family = metadata.get("source_family_id") or aliases.get(fingerprint, "source-" + fingerprint)
                previous_alias = aliases.setdefault(fingerprint, family)
                split = metadata["split"]
                for owner in (family, previous_alias, "source-" + fingerprint):
                    if owner in families and families[owner] != split:
                        raise HTTPException(409, "同一源示范已存在于另一数据划分")
                    families[owner] = split
                splits.add(split)
                metadata = {k: v for k, v in metadata.items() if k not in {"sha256", "schema_version", "array_file", "array_sha256", "size_bytes", "arrays", "T", "uncompressed_bytes", "candidate_id"}}
                metadata.update(source_family_id=family)
                metadata["provenance"] = dict(metadata["provenance"], import_origin_sha256=archive_sha256, external_quality_claim=True)
                paths.append(write_episode(normalized, "candidate-" + format(index, "06d"), arrays, metadata))
            if not paths or len(splits) != 1:
                raise HTTPException(422, "导入必须包含非空、同一划分的完整示范")
            manifest = {"id": self._import_dataset_id(import_id), "created_at": now(), "status": "READY", "task_id": original.get("task_id"),
                        "recipe_id": None, "generation_id": None, "target_episodes": len(paths), "split": next(iter(splits)),
                        "quality_origin": "imported_claim_structurally_validated", "format_verified": True,
                        "native_success_verified": False, "source_archive_sha256": archive_sha256}
            with self.lock:
                if check:
                    check()
                lease.assert_current()
                families = self._merge_families(families)
                aliases = self._merge_aliases(aliases)
                if self.dataset_assets is not None:
                    self.dataset_assets.reserve_families(families)
                self.records.write(self.root / "source-families.json", families)
                self.records.write(self.root / "source-family-aliases.json", aliases)
                result = publish_dataset(normalized, self.datasets, manifest, paths)
            return {**result, **self._link_dataset(result)}
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(422, "导入校验超过 CPU 时间预算") from exc
        finally:
            if staging.exists():
                shutil.rmtree(staging)
