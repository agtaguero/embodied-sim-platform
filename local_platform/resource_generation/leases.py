"""Owned generation inputs, using the resource worker's durable cleanup ledger."""
from contextlib import contextmanager
import hashlib

from fastapi import HTTPException

from ..asset_inspection.service import encoded, now
from ..resources.service import reference
from ..scene_composition.service import SceneCompositionService


class ResourceInputLeases(SceneCompositionService):
    inspection_type = "resource_generation"
    directory_name = "resource-generation-inputs"
    directory_env = "SIM_PLATFORM_RESOURCE_GENERATION_WORK_DIR"

    def __init__(self, composed, data_dir):
        self.composed = composed
        super().__init__(composed.files, data_dir)

    def _record(self, resource_id, version_id):
        return self.resources.get(resource_id, version_id)

    def _components(self, record):
        return self.composed._components(record)

    @contextmanager
    def prepare(self, plan, job_id):
        binding = plan["resource_binding"]
        if plan["execution"]["resource_inputs_root"] != str(self.directory):
            raise HTTPException(409, "生成输入暂存根目录已改变，请重新创建计划")
        report = {"id": "rgin-" + job_id, "inspection_type": self.inspection_type,
            "resource": reference(binding["instances"][0]["instance"]),
            "created_at": now(), "status": "running", "generation_id": job_id,
            "plan_id": plan["id"], "binding_identity_sha256": binding["identity_sha256"]}
        with self._gate():
            with self.repo.transaction():
                self.repo.db.execute("INSERT INTO asset_inspections VALUES(?,?,?,?)",
                    (report["id"], report["resource"]["version_id"], report["created_at"], encoded(report).decode()))
                for item in binding["instances"]:
                    self.repo.pin("asset_inspection", report["id"], item["instance"]["version_id"])
            try:
                scratch = self._create_staging(report)
                package = scratch / "files"
                package.mkdir()
                for item in binding["files"]:
                    path = package / item["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    digest, size = hashlib.sha256(), 0
                    with self.files.open_verified(item) as source, path.open("xb") as target:
                        for chunk in iter(lambda: source.read(1024**2), b""):
                            size += len(chunk)
                            if size > item["size_bytes"]:
                                raise HTTPException(409, "生成输入暂存期间长度变化")
                            digest.update(chunk)
                            target.write(chunk)
                    if size != item["size_bytes"] or digest.hexdigest() != item["sha256"]:
                        raise HTTPException(409, "生成输入暂存期间摘要变化")
                    path.chmod(0o444)
                # The caller must reap its worker before leaving this context.
                # The inherited open description also protects inputs if the
                # server crashes while its worker is still terminating.
                yield {"pass_fds": (self._gate_fd,), "directory": str(package)}
                report["status"] = "completed"
            except BaseException:
                report["status"] = "failed"
                raise
            finally:
                report["finished_at"] = now()
                cleaned = self._cleanup_staging(report) if "staging" in report else True
                with self.repo.transaction():
                    self.repo.db.execute("UPDATE asset_inspections SET document=? WHERE id=?",
                        (encoded(report).decode(), report["id"]))
                    if cleaned:
                        self.repo.unpin("asset_inspection", report["id"])
                if not cleaned:
                    raise HTTPException(409, "生成输入暂存无法安全清理，已保留清单和资源引用")
