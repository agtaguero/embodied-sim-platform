"""Owned generation inputs, using the resource worker's durable cleanup ledger."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import stat
import threading
import time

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
        self._lease_state = threading.local()
        self._management_lock = threading.RLock()
        super().__init__(composed.files, data_dir)

    @property
    def _gate_fd(self):
        # The inherited cleanup implementation requires a management gate.
        # Its descriptor must never be shared between concurrent Python threads.
        return getattr(self._lease_state, "gate_fd", None)

    @_gate_fd.setter
    def _gate_fd(self, value):
        self._lease_state.gate_fd = value

    @contextmanager
    def _gate(self):
        # Retain the old gate name so pre-upgrade inherited workers also prevent
        # recovery. New workers inherit only their own job lock, never this gate.
        with self._management_lock:
            fd = os.open(self.directory / "worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                deadline = time.monotonic() + 2
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= deadline:
                            raise HTTPException(409, "生成输入管理事务繁忙，或旧 worker 尚未退出") from exc
                        time.sleep(.01)
                self._gate_fd = fd
                self._recover()
                yield
            finally:
                self._gate_fd = None
                os.close(fd)

    @staticmethod
    def _lock_name(job_id):
        if not isinstance(job_id, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", job_id) is None:
            raise HTTPException(422, "生成任务 ID 不是安全的单一路径标识")
        return "job-" + hashlib.sha256(job_id.encode()).hexdigest() + ".lock"

    @contextmanager
    def _job_lock(self, report, *, create=False):
        name = self._lock_name(report["generation_id"])
        if report["id"] != "rgin-" + report["generation_id"]:
            raise ValueError("Generation input report identity changed")
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(self.directory / name, flags | (os.O_CREAT if create else 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Generation input lock is not an owned regular file")
            identity = {"schema_version": "resource-input-lease.v1", "name": name,
                        "device": info.st_dev, "inode": info.st_ino}
            if not create and report.get("input_lease") != identity:
                raise ValueError("Generation input lock identity changed")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if create:
                report["input_lease"] = identity
            previous = getattr(self._lease_state, "cleanup_report_id", None)
            try:
                if not create:
                    self._lease_state.cleanup_report_id = report["id"]
                yield fd
            finally:
                self._lease_state.cleanup_report_id = previous
        finally:
            # LOCK_UN would release the shared open description held by a child.
            os.close(fd)

    def _cleanup_staging(self, report):
        if "input_lease" in report:
            if getattr(self._lease_state, "cleanup_report_id", None) != report["id"]:
                raise RuntimeError("Generation cleanup requires this job's independently acquired lock")
        elif os.path.lexists(self.directory / self._lock_name(report["generation_id"])):
            raise ValueError("Generation input lease identity is missing")
        return super()._cleanup_staging(report)

    def _finish_report(self, report, cleaned):
        with self.repo.transaction():
            self.repo.db.execute("UPDATE asset_inspections SET document=? WHERE id=?",
                (encoded(report).decode(), report["id"]))
            if cleaned:
                self.repo.unpin("asset_inspection", report["id"])

    def _recover_report(self, report):
        if report["status"] == "running":
            report.update(status="interrupted", finished_at=now(), error="上次生成输入持有者已退出")
        cleaned = self._cleanup_staging(report) if "staging" in report else True
        self._finish_report(report, cleaned)

    def _recover(self):
        with self.repo.lock:
            rows = self.repo.db.execute("""SELECT document FROM asset_inspections WHERE
                json_extract(document,'$.inspection_type')=? AND
                (json_extract(document,'$.status')='running' OR
                json_extract(document,'$.staging_cleanup.status')='retained')""", (self.inspection_type,)).fetchall()
        for row in rows:
            report = json.loads(row[0])
            try:
                if "input_lease" in report:
                    with self._job_lock(report):
                        self._recover_report(report)
                else:
                    # Legacy reports were guarded by the management gate itself.
                    name = self._lock_name(report["generation_id"])
                    if (report["id"] != "rgin-" + report["generation_id"]
                            or os.path.lexists(self.directory / name)):
                        raise ValueError("Generation input lease identity is missing")
                    self._recover_report(report)
            except BlockingIOError:
                continue  # This job's parent or inherited child still owns it.
            except (HTTPException, OSError, ValueError, TypeError, KeyError) as exc:
                report["staging_cleanup"] = {"status": "retained", "diagnosis": str(exc)[:1000]}
                self._finish_report(report, False)

    @staticmethod
    def _check_paths(files):
        seen = set()
        for item in files:
            path = item["path"]
            if (not isinstance(path, str) or not path or "\\" in path
                    or PurePosixPath(path).is_absolute()
                    or any(part in {"", ".", ".."} for part in path.split("/"))
                    or path in seen):
                raise HTTPException(409, "生成输入路径重复或越出暂存目录")
            seen.add(path)

    def _record(self, resource_id, version_id):
        return self.resources.get(resource_id, version_id)

    def _components(self, record):
        return self.composed._components(record)

    @contextmanager
    def prepare(self, plan, job_id):
        self._lock_name(job_id)
        binding = plan["resource_binding"]
        self._check_paths(binding["files"])
        if plan["execution"]["resource_inputs_root"] != str(self.directory):
            raise HTTPException(409, "生成输入暂存根目录已改变，请重新创建计划")
        report = {"id": "rgin-" + job_id, "inspection_type": self.inspection_type,
            "resource": reference(binding["instances"][0]["instance"]),
            "created_at": now(), "status": "running", "generation_id": job_id,
            "plan_id": plan["id"], "binding_identity_sha256": binding["identity_sha256"]}
        owner = None
        registered = False
        try:
            with self._gate():
                with self.repo.lock:
                    if self.repo.db.execute("SELECT 1 FROM asset_inspections WHERE id=?", (report["id"],)).fetchone():
                        raise HTTPException(409, "生成任务输入租约已登记，不可重复进入")
                owner = self._job_lock(report, create=True)
                owner_fd = owner.__enter__()
                with self.repo.transaction():
                    self.repo.db.execute("INSERT INTO asset_inspections VALUES(?,?,?,?)",
                        (report["id"], report["resource"]["version_id"], report["created_at"], encoded(report).decode()))
                    for item in binding["instances"]:
                        self.repo.pin("asset_inspection", report["id"], item["instance"]["version_id"])
                registered = True
                scratch = self._create_staging(report)
            try:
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
                yield {"pass_fds": (owner_fd,), "directory": str(package)}
                report["status"] = "completed"
            except BaseException:
                report["status"] = "failed"
                raise
        finally:
            if registered:
                report["finished_at"] = now()
                if report["status"] == "running":
                    report["status"] = "failed"
                try:
                    with self._gate():
                        # Drop the parent's reference, then acquire a new open
                        # description. Failure proves a child still owns inputs.
                        owner.__exit__(None, None, None)
                        owner = None
                        try:
                            with self._job_lock(report):
                                cleaned = self._cleanup_staging(report) if "staging" in report else True
                        except (HTTPException, OSError, ValueError, TypeError, KeyError) as exc:
                            cleaned = False
                            report["status"] = "failed"
                            report["staging_cleanup"] = {"status": "retained", "diagnosis": str(exc)[:1000]}
                        self._finish_report(report, cleaned)
                finally:
                    if owner is not None:
                        owner.__exit__(None, None, None)
                if not cleaned:
                    raise HTTPException(409, "生成输入暂存无法安全清理，已保留清单和资源引用")
            elif owner is not None:
                owner.__exit__(None, None, None)
