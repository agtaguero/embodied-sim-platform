"""Private input copies with inherited lifetime locks and durable cleanup evidence."""
from contextlib import contextmanager
import hashlib

from fastapi import HTTPException

from ..asset_inspection.service import encoded, now
from ..resources.service import reference
from ..scene_composition.service import SceneCompositionService


class ResourceEvaluationLeases(SceneCompositionService):
    inspection_type = "resource_evaluation"
    directory_name = "resource-evaluation-inputs"
    directory_env = "SIM_PLATFORM_RESOURCE_EVALUATION_WORK_DIR"

    def __init__(self, composed, data_dir, *, capacity, worker_active):
        self.composed = composed
        self.worker_active = worker_active
        super().__init__(composed.files, data_dir, capacity=capacity)

    def _cleanup_staging(self, report):
        if self.worker_active(report['run_id']):
            report['staging_cleanup'] = {'status': 'retained',
                'diagnosis': 'Evaluation process group has not been reaped'}
            return False
        return super()._cleanup_staging(report)

    def _record(self, resource_id, version_id):
        return self.resources.get(resource_id, version_id)

    def _components(self, record):
        return self.composed._components(record)

    @contextmanager
    def prepare(self, binding, run_id):
        report = {"id": "rein-" + run_id, "inspection_type": self.inspection_type,
            "resource": reference(binding["instances"][0]["instance"]), "created_at": now(),
            "status": "running", "run_id": run_id, "binding_identity_sha256": binding["identity_sha256"]}
        with self._gate():
            with self.repo.transaction():
                self.repo.db.execute("INSERT INTO asset_inspections VALUES(?,?,?,?)",
                    (report["id"], report["resource"]["version_id"], report["created_at"], encoded(report).decode()))
                for entry in binding["instances"]:
                    self.repo.pin("asset_inspection", report["id"], entry["instance"]["version_id"])
            try:
                scratch = self._create_staging(report)
                package = scratch / "files"
                package.mkdir()
                for item in binding["files"]:
                    path = package / item["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    checksum, size = hashlib.sha256(), 0
                    with self.files.open_verified(item) as source, path.open("xb") as target:
                        for chunk in iter(lambda: source.read(1024**2), b""):
                            size += len(chunk)
                            if size > item["size_bytes"]:
                                raise HTTPException(409, "评估输入暂存期间长度变化")
                            checksum.update(chunk)
                            target.write(chunk)
                    if size != item["size_bytes"] or checksum.hexdigest() != item["sha256"]:
                        raise HTTPException(409, "评估输入暂存期间摘要变化")
                    path.chmod(0o444)
                # Caller reaps the owned worker group before leaving the lease.
                yield {"directory": str(package), "pass_fds": (self._gate_fd,)}
                report["status"] = "completed"
            except BaseException:
                report["status"] = "failed"
                raise
            finally:
                self.capacity.assert_owner()
                report["finished_at"] = now()
                cleaned = self._cleanup_staging(report) if "staging" in report else True
                with self.repo.transaction():
                    self.repo.db.execute("UPDATE asset_inspections SET document=? WHERE id=?",
                        (encoded(report).decode(), report["id"]))
                    if cleaned:
                        self.repo.unpin("asset_inspection", report["id"])
                if not cleaned:
                    raise HTTPException(409, "评估暂存目录无法安全清理，已保留清单及引用")
