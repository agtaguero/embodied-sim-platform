"""Opt-in dataset removal with live-reference checks and retained split lineage.

Retention is a dry-run recommendation, never a background deletion policy.
Only published dataset files are removed; job evidence and exported copies have
independent ownership and are deliberately outside the deletion boundary.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import stat
import uuid

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from local_platform.native.content import digest, safe_path

TERMINAL = {"succeeded", "partial", "failed", "cancelled", "interrupted"}


class RetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    older_than_days: int = Field(default=30, ge=0, le=36500)
    keep_latest_per_task_split: int = Field(default=1, ge=1, le=10000)


class DatasetPinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pinned: bool


class DatasetDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_dataset_id: str = Field(min_length=1, max_length=128)


def _inventory(directory):
    """Never follow links or unlink files outside a reviewed dataset tree."""
    entries = []
    for root, folders, files in os.walk(directory, followlinks=False):
        for name in sorted(folders + files):
            path = Path(root) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise ValueError("数据集含符号链接或特殊文件，不能自动删除")
            entries.append({"path": path.relative_to(directory).as_posix(), "size": info.st_size if path.is_file() else 0,
                            "mtime_ns": info.st_mtime_ns, "inode": info.st_ino, "mode": info.st_mode})
    return sorted(entries, key=lambda value: value["path"])


class DatasetLifecycleMixin:
    def _dataset_lifecycle_guard(self):
        return getattr(self, "batch_gate", self).lock

    def _dataset_pins(self):
        path = self.root / "dataset-pins.json"
        return self.records.read(path) if self.records.exists(path) else {}

    def pin_dataset(self, dataset_id, pinned):
        with self.lock:
            self.dataset(dataset_id)
            with self.records.transaction():
                pins = self._dataset_pins()
                pins[dataset_id] = bool(pinned)
                self.records.write(self.root / "dataset-pins.json", pins)
            return {"dataset_id": dataset_id, "pinned": bool(pinned)}

    def _dataset_review_lock(self, dataset_id):
        if getattr(self, "domain_files", None) is None:
            return nullcontext(True)
        return self.records.database.dataset_access(dataset_id, exclusive=True)

    def dataset_deletion_preview(self, dataset_id):
        with self._dataset_review_lock(dataset_id) as available:
            return self._dataset_preview(dataset_id, available)

    def _dataset_preview(self, dataset_id, available):
        with self._dataset_lifecycle_guard(), self.lock:
            manifest = self.dataset(dataset_id)
            directory = self.dataset_directory(dataset_id, manifest_only=True)
            families = {entry.get("source_family_id") for entry in manifest["episodes"]} - {None}
            reasons, references = [], []
            pinned = self._dataset_pins().get(dataset_id, False)
            if pinned:
                reasons.append("数据集已固定保留")
            if not available or getattr(self, "_export_leases", {}).get(dataset_id):
                references.append({"kind": "active_export", "id": dataset_id})
            if getattr(self, "dataset_assets", None) is not None:
                references.extend(self.dataset_assets.deletion_references(dataset_id))
            for other in self.list_datasets()["items"]:
                if other["id"] == dataset_id:
                    continue
                if dataset_id in {other.get("source_dataset_id"), other.get("parent_dataset_id")}:
                    references.append({"kind": "dataset", "id": other["id"]})
            for job in self.list_jobs()["items"]:
                gate = getattr(self, "batch_gate", None)
                owner = gate.service.claimed_by("generation", job["plan_id"]) if gate and gate.service else None
                if owner and (job.get("dataset_id") == dataset_id or manifest.get("generation_id") == job["id"]):
                    references.append({"kind": "generation_batch", "id": owner})
                if job["status"] in TERMINAL and job["id"] not in self.processes and job["id"] not in self.executing:
                    continue
                plan = self.plan(job["plan_id"])
                source = plan.get("source") or {}
                source_manifest = source.get("manifest") or {}
                source_families = {entry.get("source_family_id") for entry in source_manifest.get("episodes", [])} - {None}
                if (source.get("dataset_id") == dataset_id or plan.get("request", {}).get("source_dataset_id") == dataset_id
                        or families.intersection(source_families) or job.get("dataset_id") == dataset_id
                        or manifest.get("generation_id") == job["id"]):
                    references.append({"kind": "active_job", "id": job["id"]})
            if references:
                reasons.append("仍被派生数据集、活动作业或导出引用，请先等待活动操作完成并处理派生版本")
            try:
                files = getattr(self, "domain_files", None)
                if files is None:
                    inventory = _inventory(directory)
                else:
                    inventory = [{"path": row["path"], "size": row["size_bytes"], "sha256": row["sha256"],
                                  "revision": row["revision"], "artifact_id": row["artifact_id"], "mode": stat.S_IFREG}
                                 for row in files.lookup(files.name(directory), tree=True)]
            except (OSError, ValueError) as exc:
                reasons.append(str(exc))
                inventory = []
            value = {"dataset_id": dataset_id, "dataset_sha256": manifest["sha256"], "pinned": pinned,
                     "can_delete": not reasons, "reasons": reasons,
                     "references": sorted(references, key=lambda item: (item["kind"], item["id"])),
                     "published_bytes": sum(entry["size"] for entry in inventory), "file_count": sum(stat.S_ISREG(entry["mode"]) for entry in inventory),
                     "inventory_sha256": digest(inventory), "source_family_count": len(families),
                     "preserved": ["源家族与 TRAIN/DEV/TEST 划分账本", "生成计划、作业和候选记录", "已经下载或导出的独立副本"],
                     "scope": "仅永久删除该已发布数据集目录；原始作业副本仍可能占用磁盘"}
            if getattr(self, "domain_files", None) is not None:
                value["scope"] = "撤下该数据集的业务引用；封存版本和历史归档按原保留规则管理"
            if manifest.get("purpose") == "NATIVE_VALIDATION":
                value["scope"] += "；若当前验收证据依赖此数据集，删除后当前原生验收准入将失效，审计记录和导出副本保留"
            value["preview_sha256"] = digest(value)
            return value

    def delete_dataset(self, dataset_id, request):
        request = DatasetDeleteRequest.model_validate(request).model_dump()
        with self._dataset_review_lock(dataset_id) as available, self._dataset_lifecycle_guard(), self.lock:
            preview = self._dataset_preview(dataset_id, available)
            if request["confirm_dataset_id"] != dataset_id:
                raise HTTPException(409, "确认的数据集 ID 不匹配")
            if request["preview_sha256"] != preview["preview_sha256"]:
                raise HTTPException(409, "数据或引用已变化，请重新预览删除范围")
            if not preview["can_delete"]:
                raise HTTPException(409, "；".join(preview["reasons"]))
            if getattr(self, "domain_files", None) is not None:
                with self.records.transaction():
                    db = self.records.database.db
                    for domain in ("assets", "resources"):
                        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,943))", (domain,))
                    if self._dataset_preview(dataset_id, available)["preview_sha256"] != preview["preview_sha256"]:
                        raise HTTPException(409, "数据或引用已变化，请重新预览删除范围")
                    record = {**preview, "deleted_at": datetime.now(timezone.utc).isoformat(),
                              "status": "deleted", "phase": "complete", "data_removed": False}
                    if self.dataset_assets is not None:
                        db.execute("UPDATE sim_assets.managed_bindings SET current_state=%s WHERE dataset_id=%s",
                                   (self.dataset_assets.deleted_state(), dataset_id))
                        db.execute("DELETE FROM sim_resources.resource_external_references "
                                   "WHERE owner_kind='generation_dataset' AND owner_id=%s", (dataset_id,))
                    self.records.write(self._resource("dataset-deletions", dataset_id), record)
                return {"dataset_id": dataset_id, "status": "deleted", "deleted_bytes": preview["published_bytes"],
                        "preserved": preview["preserved"]}
            directory = self.dataset_directory(dataset_id)
            trash = self.datasets / (".deleting-" + uuid.uuid4().hex)
            # Keep a durable tombstone before unlinking. Source-family maps are
            # never erased: deleting/reimporting cannot bypass split isolation.
            record = dict(preview, deleted_at=datetime.now(timezone.utc).isoformat(), status="deleting",
                          recovery_directory=str(trash), phase="detach", data_removed=False)
            records = self.root / "dataset-deletions"
            records.mkdir(exist_ok=True)
            record_path = safe_path(records, dataset_id + ".json")
            self.records.write(record_path, record)
            try:
                directory.rename(trash)
            except OSError as exc:
                record.update(status="detach_failed", error=str(exc))
                self.records.write(record_path, record)
                raise HTTPException(500, "删除未完成：无法隔离数据集目录，原文件尚未清理；请检查 dataset-deletions 记录") from exc
            record["phase"] = "asset_sync"
            self.records.write(record_path, record)
            if getattr(self, "dataset_assets", None) is not None:
                try:
                    self.dataset_assets.after_deleted(dataset_id)
                except Exception as exc:
                    record.update(status="asset_sync_failed", error=str(exc))
                    self.records.write(record_path, record)
                    raise HTTPException(500, "删除未完成：资产状态同步失败，数据仍保留在恢复目录；请检查 dataset-deletions 记录") from exc
            record["phase"] = "file_cleanup"
            self.records.write(record_path, record)
            try:
                shutil.rmtree(trash)
            except OSError as exc:
                # A failed deletion may be partial; retain a precise recovery
                # location instead of presenting it as a complete dataset.
                record.update(status="cleanup_failed", recovery_directory=str(trash), error=str(exc))
                self.records.write(record_path, record)
                raise HTTPException(500, "删除未完成；已保留清理记录与剩余文件，请检查 dataset-deletions 记录") from exc
            record.update(phase="reference_cleanup", data_removed=True)
            self.records.write(record_path, record)
            if getattr(self, "dataset_assets", None) is not None:
                try:
                    self.dataset_assets.release_deleted_references(dataset_id)
                except Exception as exc:
                    record.update(status="reference_cleanup_failed", error=str(exc))
                    self.records.write(record_path, record)
                    raise HTTPException(500, "数据文件已删除，但关联引用清理未完成；请检查 dataset-deletions 记录") from exc
            record.update(status="deleted", phase="complete")
            self.records.write(record_path, record)
            return {"dataset_id": dataset_id, "status": "deleted", "deleted_bytes": preview["published_bytes"],
                    "preserved": preview["preserved"]}

    def retention_preview(self, request):
        request = RetentionRequest.model_validate(request).model_dump()
        with self._dataset_lifecycle_guard(), self.lock:
            manifests = self.list_datasets()["items"]
            cutoff = datetime.now(timezone.utc) - timedelta(days=request["older_than_days"])
            def timestamp(manifest):
                try:
                    value = datetime.fromisoformat(manifest["created_at"].replace("Z", "+00:00"))
                    return value if value.tzinfo else datetime.max.replace(tzinfo=timezone.utc)
                except (KeyError, ValueError, TypeError):
                    return datetime.max.replace(tzinfo=timezone.utc)
            # Compare instants, not ISO string order with potentially different
            # offsets. Unknown dates are conservatively treated as newest.
            manifests.sort(key=timestamp, reverse=True)
            groups, items = {}, []
            for manifest in manifests:
                key = (manifest.get("task_id"), manifest.get("split"))
                group = groups.setdefault(key, [])
                group.append(manifest["id"])
                preview = self.dataset_deletion_preview(manifest["id"])
                reasons = list(preview["reasons"])
                if len(group) <= request["keep_latest_per_task_split"]:
                    reasons.append("保留每个任务与划分的最新版本")
                if manifest.get("split") == "TEST":
                    reasons.append("保留测试集")
                try:
                    created = datetime.fromisoformat(manifest["created_at"].replace("Z", "+00:00"))
                    if created.tzinfo is None or created > cutoff:
                        reasons.append("未达到保留期限或创建时间没有时区")
                except (KeyError, ValueError, TypeError):
                    reasons.append("无法核验创建时间")
                items.append({"dataset_id": manifest["id"], "task_id": manifest.get("task_id"), "split": manifest.get("split"),
                              "candidate": not reasons, "reasons": reasons, "published_bytes": preview["published_bytes"]})
            return {"automatic_deletion": False, "policy": request, "items": items,
                    "candidate_count": sum(item["candidate"] for item in items),
                    "candidate_bytes": sum(item["published_bytes"] for item in items if item["candidate"]),
                    "notice": "仅预览建议，不修改任何文件；逐个数据集重新预览并确认后才可删除"}
