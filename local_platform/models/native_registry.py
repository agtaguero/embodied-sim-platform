"""Benchmark-independent model qualification queue and lifecycle."""
from pathlib import Path
import queue
import subprocess
import threading
import uuid
from local_platform.worker_resources import DispatchPool
import time
from local_platform.native.environment import process_environment
from local_platform.native.serde import now
from local_platform.native.supervised_process import SupervisedProcess
ROOT = Path(__file__).resolve().parents[2]
PATH_FIELDS = ("binding_path", "model_python", "native_python", "native_source")

class NativeModelRegistry:
    qualification_name = "Native"

    def __init__(self, manager, *, binding_path=None, native_python=None, model_python=None,
                 native_source=None, validation_timeout=None):
        self.manager = manager
        # VersionedModels delegates local records but also exposes external IDs.
        # Qualification owns only the local store, whose public reads may call us.
        self.models = getattr(manager.models, "legacy", manager.models)
        self.compute_lock = manager.compute_lock
        self.overrides = {key: value for key, value in locals().items()
                          if key in (*PATH_FIELDS, "validation_timeout") and value is not None}
        self.queue, self.stop = queue.Queue(), threading.Event()
        self.processes, self._pending_execution_cleanup = {}, {}
        self.thread = None
        self.dispatch_pool = None


    def _update(self, identifier, lease=None, **changes):
        with self.models.lock:
            if lease is not None:
                lease.assert_current()
            model = self._owned(identifier)
            if model["status"] == "VALIDATING":
                model.update(changes)
                self.models._save("models", model)
            return model


    def start(self):
        if self.thread and self.thread.is_alive():
            return
        from local_platform.persistence.business_queue import for_capacity
        durable = for_capacity(self.compute_lock)
        for model in self.models.list():
            if self.owns(model) and model["status"] == "VALIDATING":
                if durable and durable.restart_state("qualification-" + self.qualification_name.lower(), model["id"]):
                    continue
                self._update(model["id"], status="BLOCKED", validation_stage="interrupted",
                             error="服务重启中断资格验证；需要显式重新验证", finished_at=now())
        self.dispatch_pool = DispatchPool(self.queue, self.execute, self.compute_lock, self.stop,
                                          self.qualification_name.lower() + "-qualification", resource_mode="gpu",
                                          workload="execution", business_lane="qualification-" + self.qualification_name.lower()).start()
        self.thread = self.dispatch_pool.thread


    def cancel(self, identifier):
        model = self._update(identifier, status="BLOCKED", validation_stage="cancelled",
                             error="用户已取消资格验证", finished_at=now())
        with self.models.lock:
            process = self.processes.get(identifier)
        if process is not None:
            self.models.terminate(process)
        return model


    supervisor_pid_env = None

    def _run(self, identifier, command, lease, deadline, cancelled, log, environment=None):
        from local_platform.native.leases import execution_pass_fds as _execution_pass_fds
        with self.models.lock:
            lease.assert_current()
            if cancelled():
                raise RuntimeError("Qualification cancelled")
            process = SupervisedProcess(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                receipt_path=self.models.directory / "models" / identifier / ("cleanup-" + uuid.uuid4().hex + ".json"), discard_receipt=True,
                parent_pid_env=self.supervisor_pid_env,
                started=lambda child: self.processes.__setitem__(identifier, child),
                start_new_session=True, pass_fds=_execution_pass_fds(self.compute_lock, lease),
                env=lease.child_environment(process_environment({}) if environment is None else environment))
            self.processes[identifier] = process
        while process.poll() is None:
            if cancelled():
                raise RuntimeError("Qualification cancelled")
            if time.monotonic() >= deadline:
                raise RuntimeError("Qualification exceeded its wall-clock budget")
            lease.assert_current()
            time.sleep(.1)
        # Reap the process group before starting the next stage or granting READY.
        self.models.terminate(process)
        with self.models.lock:
            self.processes.pop(identifier, None)
        if process.returncode:
            raise RuntimeError(f"Controlled qualification subprocess failed ({process.returncode})")


    def close(self):
        from local_platform.native.leases import reap_execution as _reap_execution
        self.stop.set()
        from local_platform.persistence.business_queue import detaching
        errors = []
        for model in ([] if detaching(self.compute_lock) else self.models.list()):
            if self.owns(model) and model["status"] == "VALIDATING":
                try:
                    self.cancel(model["id"])
                except Exception as exc:
                    errors.append(exc)
        if self.dispatch_pool is not None:
            self.dispatch_pool.close(timeout=10)
        with self.models.lock:
            pending = list(self._pending_execution_cleanup.items())
        for identifier, (process, lease, outcome) in pending:
            _reap_execution(self.models, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)
        if self.processes or self._pending_execution_cleanup or (self.thread and self.thread.is_alive()):
            raise errors[-1] if errors else RuntimeError(self.qualification_name + " qualification subprocesses remain active")
