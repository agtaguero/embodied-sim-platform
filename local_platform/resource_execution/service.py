"""Local bounded worker adapter with durable, version-bound trial evidence."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil
import threading
from contextvars import ContextVar
import tempfile
from uuid import uuid4

from fastapi import HTTPException

from local_platform.persistence.domain import local_schema
from ..native.worker_identity import worker_code_identity
from ..native.service_gate import ConcurrentServiceGate
from ..worker_resources import cpu_lease, reap_process
from ..execution_capacity.configuration import dispatch_workers

from ..resources.service import digest, reference
from .template import TASK_ID, LIMITATIONS, compile_task, create_template, resolve, sample_settings, check_native_constraints
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

ROOT = Path(__file__).resolve().parents[2]
MAX_BUNDLE_BYTES = 8 * 1024**2


def now():
    return datetime.now(timezone.utc).isoformat()


class ResourceExecutionService:
    def __init__(self, resources, data_dir, *, runner=None, capacity=None):
        self.resources = resources
        self.capacity = capacity
        self.repo = resources.repository
        self.directory = Path(data_dir) / "resource-execution"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.owner_gate = ConcurrentServiceGate(self.directory / 'worker.lock')
        self.execution_lease = ContextVar('resource_lease_' + str(id(self)), default=None)
        self.processes, self.pending_leases = {}, {}
        self.stop = threading.Event()
        self.python = os.environ.get("SIM_PLATFORM_RESOURCE_PYTHON", sys.executable)
        self.runner = runner or self._run_worker
        with self.repo.lock:
            local_schema(self.repo.db, """
                CREATE TABLE IF NOT EXISTS native_resource_instances (
                    version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
                    content_sha256 TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS native_resource_trials (
                    id TEXT PRIMARY KEY, document TEXT NOT NULL
                );
            """)
            self.repo.db.commit()
        # Constructors cannot recover records before application ownership.
        if capacity is not None and getattr(capacity, 'public_admission', False) is not True and capacity.snapshot()['status'] != 'unavailable':
            try:
                with self._gate():
                    pass
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise

    def _recover(self):
        with self.repo.transaction():
            rows = self.repo.db.execute("SELECT document FROM native_resource_trials WHERE json_extract(document,'$.status')='running'").fetchall()
            for row in rows:
                record = json.loads(row[0])
                record.update(status="interrupted", finished_at=now(), error="服务重启，原生请求未完成；需显式重新试运行")
                self._save(record)

    @contextmanager
    def _gate(self):
        with self.owner_gate.claim(self.capacity, self._recover):
            yield

    @contextmanager
    def _execution(self, identifier):
        with self._gate(), cpu_lease(self.capacity, 'resource_trial', identifier, cancel=self.stop,
                                     pending=self.pending_leases) as lease:
            token = self.execution_lease.set(lease)
            try:
                yield lease
            finally:
                self.execution_lease.reset(token)

    def _assert_execution(self):
        lease = self.execution_lease.get()
        if lease is None:
            raise RuntimeError('Resource publication requires an active resource lease')
        lease.assert_current()
        return lease

    def start(self):
        self.stop.clear()
        with self._gate():
            pass

    def close(self):
        self.stop.set()
        with self.owner_gate.lock:
            processes = tuple(self.processes.items())
        for identifier, process in processes:
            reap_process(process)
            with self.owner_gate.lock:
                self.processes.pop(identifier, None)
        with self.owner_gate.lock:
            if self.owner_gate.users:
                raise RuntimeError('Resource requests are still publishing; retain control-plane ownership')
        for identifier, lease in tuple(self.pending_leases.items()):
            lease.release('failed')
            self.pending_leases.pop(identifier)

    def _run_worker(self, request):
        lease = self._assert_execution()
        request = dict(request, implementation_sha256=worker_code_identity('local_platform.resource_execution.worker', ROOT))
        if getattr(lease, 'remote', False):
            with lease.run('cli.resource_execution',
                    {'request': request, 'result_path': {'$output': 'result.json'}}, timeout=90,
                    allow_failure=True) as result:
                if result.attempt['state'] == 'failed':
                    lease.assert_current(failed_report=True)
                    raise HTTPException(502, '原生资源工作器执行失败，执行记录 ' + result.attempt['attempt_id'])
                value = result.json('result.json', 2 * 1024**2)
                lease.assert_current()
                if not isinstance(value, dict):
                    raise HTTPException(422, '原生执行未返回结果对象')
                if 'error' in value:
                    raise HTTPException(422, '原生执行失败：' + str(value['error'])[:600])
                return value
        env = lease.child_environment(allowed_environment(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(ROOT),
                                            SIM_PLATFORM_RESOURCE_PARENT_PID=str(os.getpid())))
        from local_platform.native.software_egl_driver import software_environment
        env.update(software_environment())
        scratch = Path(tempfile.mkdtemp(prefix='request-', dir=self.directory))
        process = None
        try:
            request_path, result_path = scratch / "request.json", scratch / "result.json"
            request_path.write_text(json.dumps(request, allow_nan=False))
            try:
                with (scratch / "stderr.log").open("wb") as stderr:
                    with self.owner_gate.lock:
                        if self.stop.is_set():
                            raise RuntimeError('Resource execution service is stopping')
                        lease.assert_current()
                        process = SupervisedProcess([self.python, "-m", "local_platform.resource_execution.entrypoint",
                                                   str(request_path), str(result_path)], cwd=ROOT, env=env,
                                                   receipt_path=self.directory / ("cleanup-" + uuid4().hex + ".json"), discard_receipt=True,
                                                   started=lambda child: self.processes.__setitem__(lease.id, child),
                                                   parent_pid_env="SIM_PLATFORM_RESOURCE_PARENT_PID",
                                                   stdout=subprocess.DEVNULL, stderr=stderr, start_new_session=True,
                                                   pass_fds=(*lease.pass_fds, self.owner_gate.descriptor))
                        self.processes[lease.id] = process
                    process.wait(timeout=90)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise HTTPException(503, "原生worker不可用或超过90秒限制：" + type(exc).__name__) from exc
            finally:
                if process is None:
                    with self.owner_gate.lock:
                        process = self.processes.get(lease.id)
                if process is not None:
                    reap_process(process)
                    with self.owner_gate.lock:
                        self.processes.pop(lease.id, None)
            lease.assert_current()
            if not result_path.is_file() or result_path.stat().st_size > 2 * 1024**2:
                log = scratch / "stderr.log"
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 2000))
                    tail = stream.read(2000).decode("utf-8", errors="replace")
                raise HTTPException(502, f"原生worker未返回有界结果(exit={process.returncode})；诊断尾部：{tail}")
            try:
                result = json.loads(result_path.read_text())
            except (ValueError, UnicodeError) as exc:
                raise HTTPException(502, "原生worker结果格式无效") from exc
            if process.returncode or "error" in result:
                raise HTTPException(422, "原生执行失败：" + str(result.get("error", "worker exited"))[:600])
            return result
        finally:
            with self.owner_gate.lock:
                reaped = lease.id not in self.processes
            if reaped:
                shutil.rmtree(scratch)

    def templates(self):
        return {"items": [{"template_id": TASK_ID, "name": "MuJoCo · Panda 推方块",
                            "purpose": "configuration_trial", "limitations": LIMITATIONS,
                            "max_control_steps": 120, "supports_native_saved_state": True}],
                "execution": {"adapter": "local_subprocess", "concurrency": (
                    dispatch_workers(self.capacity.snapshot()) if self.capacity is not None and
                    self.capacity.snapshot()['cpu_slots'] is not None else None), "timeout_seconds": 90,
                              "durable_queue": False, "automatic_retry": False}}

    def create_template(self, name):
        return create_template(self.resources, name)

    def validate(self, ref):
        with self.repo.lock:
            task, scene = compile_task(self.resources, ref)
            return {"status": "configuration_supported", "task": reference(task), "scene": reference(scene),
                    "native_checked": False, "limitations": LIMITATIONS}

    def sample(self, task_ref, seed, name):
        with self._execution('sample-' + uuid4().hex):
            with self.repo.lock:
                task, scene = compile_task(self.resources, task_ref)
                settings, attempts = sample_settings(scene, seed)
            native = self.runner({"operation": "sample", "settings": settings, "render": False})
            snapshot = native["snapshot"]
            constraints = check_native_constraints(scene, settings, native["observation"])
            with self.repo.transaction():
                self._assert_execution()
                # Re-resolve after the native operation, so concurrent deletion cannot orphan it.
                compile_task(self.resources, task_ref)
                instance = self.resources._create({"kind": "instance", "name": name, "data": {
                    "task": task_ref, "seed": seed, "sampling_method": "seeded" if scene["data"]["randomization"] else "fixed",
                    "sampled_parameters": {"settings": settings, "attempts": attempts, "sampler": "python-random-v1"},
                    "initial_state": native["initial_state"],
                    "static_configuration": {"template_id": TASK_ID, "native_snapshot": snapshot, "native_constraints": constraints}}})
                self.repo.db.execute("INSERT INTO native_resource_instances VALUES(?,?,?)",
                                     (instance["version_id"], instance["content_sha256"], digest(snapshot)))
            return {"instance": instance, "native_validation": {"status": "sampled", "snapshot_sha256": digest(snapshot),
                     "runtime_identity": snapshot["runtime_identity"], "observation": native["observation"], "constraints": constraints}}

    def _instance(self, ref):
        instance = resolve(self.resources, ref, "instance")
        row = self.repo.db.execute("SELECT content_sha256,snapshot_sha256 FROM native_resource_instances WHERE version_id=?",
                                   (ref["version_id"],)).fetchone()
        if row is None or row[0] != instance["content_sha256"]:
            raise HTTPException(409, "该实例没有本机原生采样证据；请从任务版本重新采样")
        snapshot = instance["data"]["static_configuration"]["native_snapshot"]
        if digest(snapshot) != row[1]:
            raise HTTPException(409, "原生初态摘要不一致")
        task, _ = compile_task(self.resources, instance["data"]["task"])
        return instance, task, snapshot

    def trial(self, instance_ref, *, max_steps=None, render=False):
        with self._execution('trial-' + uuid4().hex):
            with self.repo.transaction():
                instance, task, snapshot = self._instance(instance_ref)
                steps = max_steps if max_steps is not None else task["data"]["max_steps"]
                if not 1 <= steps <= task["data"]["max_steps"]:
                    raise HTTPException(422, "试运行步数不能超过任务的max_steps")
                bundle = self.resources.export(instance["resource_id"], instance["version_id"], max_bytes=MAX_BUNDLE_BYTES)
                record = {"trial_id": "trial_" + uuid4().hex, "status": "running", "created_at": now(),
                          "purpose": "configuration_trial", "instance": instance_ref,
                          "resource_bundle": bundle, "snapshot_sha256": digest(snapshot),
                          "requested_steps": steps, "render": render, "result": None, "error": None}
                self._save(record)
                self.repo.pin("resource_trial", record["trial_id"], instance_ref["version_id"])
            try:
                result = self.runner({"operation": "trial", "settings": instance["data"]["sampled_parameters"]["settings"],
                                      "snapshot": snapshot, "max_steps": steps, "render": render})
                record.update(status="completed", result=result)
            except Exception as exc:
                record.update(status="failed", error=str(exc.detail if isinstance(exc, HTTPException) else exc)[:800])
            record["finished_at"] = now()
            with self.repo.transaction():
                self._assert_execution()
                self._save(record)
            return record

    def _save(self, record):
        self.repo.db.execute("INSERT INTO native_resource_trials VALUES(?,?) ON CONFLICT(id) DO UPDATE SET document=excluded.document",
                             (record["trial_id"], json.dumps(record, allow_nan=False)))

    def get(self, trial_id):
        with self.repo.lock:
            row = self.repo.db.execute("SELECT document FROM native_resource_trials WHERE id=?", (trial_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "试运行不存在")
            return json.loads(row[0])

    def list(self, page, page_size):
        with self.repo.lock:
            total = self.repo.db.execute("SELECT COUNT(*) FROM native_resource_trials").fetchone()[0]
            offset = (page - 1) * page_size
            if offset >= total:
                return {"items": [], "total": total, "page": page, "page_size": page_size}
            rows = self.repo.db.execute("SELECT document FROM native_resource_trials ORDER BY rowid DESC LIMIT ? OFFSET ?",
                                       (page_size, offset)).fetchall()
            items = []
            for row in rows:
                item = json.loads(row[0])
                items.append({key: item.get(key) for key in ("trial_id", "status", "created_at", "finished_at", "instance", "purpose", "error")})
            return {"items": items, "total": total, "page": page, "page_size": page_size}

    def delete(self, trial_id):
        with self.repo.transaction():
            record = self.get(trial_id)
            if record["status"] == "running":
                raise HTTPException(409, "执行中的试运行不能删除")
            self.repo.unpin("resource_trial", trial_id)
            self.repo.db.execute("DELETE FROM native_resource_trials WHERE id=?", (trial_id,))
        return {"deleted": True}
