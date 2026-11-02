"""Explicit control-plane services sharing one claim/mutation boundary.

Lock order is gate -> one child control lock. Worker publication never takes
the gate. Actors are context-local, so another HTTP thread cannot borrow a
controller's ownership while it submits or retries a claimed plan.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import threading

from fastapi import HTTPException

from ..generation_display import DisplayGenerationService
from ..model_generation.service import ModelGenerationService


class BatchMutationGate:
    def __init__(self):
        self.lock = threading.RLock()
        self.actor = ContextVar("generation_batch_actor", default=None)
        self.service = None

    def attach(self, service):
        with self.lock:
            self.service = service

    @contextmanager
    def as_owner(self, identifier):
        with self.lock:
            token = self.actor.set(identifier)
            try:
                yield
            finally:
                self.actor.reset(token)

    @contextmanager
    def mutation(self, kind, plan_id):
        with self.lock:
            owner = self.service.claimed_by(kind, plan_id) if self.service else None
            if owner and owner != self.actor.get():
                raise HTTPException(409, "此计划由批次 " + owner + " 管理，请使用批次控制")
            yield


class ControlledGenerationService(DisplayGenerationService):
    def __init__(self, *args, batch_gate, **kwargs):
        self.batch_gate = batch_gate
        super().__init__(*args, **kwargs)

    def submit(self, plan_id, key=None, *, retry_of=None):
        with self.batch_gate.mutation("generation", plan_id):
            return super().submit(plan_id, key, retry_of=retry_of)

    def retry(self, job_id, key=None):
        with self.batch_gate.lock:
            with self.batch_gate.mutation("generation", self.job(job_id)["plan_id"]):
                return super().retry(job_id, key)

    def cancel(self, job_id):
        with self.batch_gate.lock:
            with self.batch_gate.mutation("generation", self.job(job_id)["plan_id"]):
                return super().cancel(job_id)

    def archive_plan(self, plan_id):
        with self.batch_gate.mutation("generation", plan_id):
            return super().archive_plan(plan_id)


class ControlledModelGenerationService(ModelGenerationService):
    def __init__(self, *args, batch_gate, **kwargs):
        self.batch_gate = batch_gate
        super().__init__(*args, **kwargs)

    def execute_plan(self, identifier, key=None):
        with self.batch_gate.mutation("model", identifier):
            return super().execute_plan(identifier, key)

    def resume(self, identifier, key=None):
        with self.batch_gate.mutation("model", identifier):
            return super().resume(identifier, key)

    def cancel(self, identifier):
        with self.batch_gate.mutation("model", identifier):
            return super().cancel(identifier)

    def archive(self, identifier):
        with self.batch_gate.mutation("model", identifier):
            return super().archive(identifier)
