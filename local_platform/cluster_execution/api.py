"""Control-plane routes and authenticated Pod callbacks."""
from __future__ import annotations

from uuid import UUID

from fastapi import Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .models import AttemptConflict, AttemptFenced, ClusterUnavailable, ObservationPending, PodAlreadyBound, ResultConflict
from .ledger.errors import AdmissionPaused, QueueFull, UploadTooLarge


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=128)
    handler: str = Field(min_length=1, max_length=96)
    payload: dict


class WorkerCallback(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fencing_token: int = Field(ge=1)
    pod_uid: str = Field(min_length=1, max_length=128)


class WorkerStart(WorkerCallback):
    evidence: dict


class WorkerResult(WorkerCallback):
    result: dict


class WorkerHeartbeat(WorkerCallback):
    evidence: dict = Field(default_factory=dict)


class TaskCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1, strict=True)


def invoke(call, *args, internal=False, **kwargs):
    try:
        return call(*args, **kwargs)
    except ObservationPending as exc:
        raise HTTPException(425, str(exc), headers={"Retry-After": "1"}) from exc
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except QueueFull as exc:
        raise HTTPException(429, str(exc)) from exc
    except AdmissionPaused as exc:
        raise HTTPException(503, str(exc)) from exc
    except PodAlreadyBound as exc:
        raise HTTPException(409 if internal else 403, str(exc)) from exc
    except ResultConflict as exc:
        raise HTTPException(409 if internal else 403, 'RESULT_CONFLICT' if internal else str(exc)) from exc
    except AttemptFenced as exc:
        raise HTTPException(403, str(exc)) from exc
    except AttemptConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ClusterUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, '跨节点执行不存在') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

def identity(body, authorization):
    if not authorization or not authorization.startswith('Bearer ') or not authorization[7:]:
        raise HTTPException(401, 'Worker bearer token required')
    return {'fencing_token': body.fencing_token, 'pod_uid': body.pod_uid, 'token': authorization[7:]}


def mount_versioned_tasks(app, task_store, freeze, *, orchestrated_stop=False):
    @app.post('/api/v2/tasks', status_code=202)
    def versioned_submit(body: TaskCreate, idempotency_key: str = Header(min_length=1, max_length=128)):
        store = task_store()
        request = invoke(freeze, body)
        from local_platform.persistence.business_queue import public_submission
        with public_submission():
            return invoke(store.accept_task, body.scope, body.run_id, idempotency_key, request)

    @app.get('/api/v2/business-work/{lane}/{source_id}')
    def domain_work(lane: str, source_id: str):
        from local_platform.persistence.business_queue import BusinessQueue
        return invoke(BusinessQueue(task_store()).read, lane, source_id)

    @app.get('/api/v2/tasks/{task_id}')
    def versioned_task(task_id: UUID):
        return invoke(task_store().task_detail, str(task_id), project="default")

    @app.get('/api/v2/tasks/{task_id}/events')
    def task_events(task_id: UUID, cursor: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=500)):
        return invoke(task_store().task_events, str(task_id), project="default", cursor=cursor, limit=limit)

    @app.post('/api/v2/tasks/{task_id}/cancel', status_code=202)
    def versioned_cancel(task_id: UUID, body: TaskCommand, idempotency_key: str = Header(min_length=1, max_length=128)):
        return invoke(task_store().request_cancel, str(task_id), project="default", actor="team",
                      key=idempotency_key, expected_revision=body.expected_revision, orchestrated_stop=orchestrated_stop)

    @app.post('/api/v2/tasks/{task_id}/retry', status_code=202)
    def versioned_retry(task_id: UUID, body: TaskCommand, idempotency_key: str = Header(min_length=1, max_length=128)):
        return invoke(task_store().request_retry, str(task_id), project='default', actor='team',
                      key=idempotency_key, expected_revision=body.expected_revision)


def mount_worker_callbacks(app, prefix, callbacks, *, internal=False):
    grant = "grant" if internal else "start"
    complete = "complete" if internal else "result"

    def reply(call, attempt_id, body, authorization, **fields):
        value = invoke(call, attempt_id, internal=internal, **identity(body, authorization), **fields)
        if not internal:
            return value
        return {key: value[key] for key in ("accepted", "attempt_id", "fencing_token", "pod_uid",
                "worker_lease", "cancelled", "candidate_receipt") if key in value}

    @app.post(prefix + '/{attempt_id}/' + grant)
    def start(attempt_id: str, body: WorkerStart, authorization: str | None = Header(default=None)):
        return reply(callbacks().start_worker, attempt_id, body, authorization, evidence=body.evidence)

    @app.post(prefix + '/{attempt_id}/heartbeat')
    def heartbeat(attempt_id: str, body: WorkerHeartbeat, authorization: str | None = Header(default=None)):
        return reply(callbacks().heartbeat, attempt_id, body, authorization, evidence=body.evidence)

    @app.post(prefix + '/{attempt_id}/' + complete)
    def result(attempt_id: str, body: WorkerResult, authorization: str | None = Header(default=None)):
        return reply(callbacks().publish, attempt_id, body, authorization, result=body.result)


def mount_cluster_execution_api(app, service, *, history_credential=None, split=False):
    def available():
        if service is None:
            raise HTTPException(503, '尚未配置 Kubernetes 资源池')
        return service

    def task_store():
        store = available().executor.store
        if not hasattr(store, "unit_of_work"):
            raise HTTPException(503, "任务事务库尚未配置")
        return store

    def freeze(body):
        cluster = available()
        profile = cluster.profile_for(body.handler, route=body.scope)
        return cluster.executor.frozen_request(handler=body.handler, payload=body.payload, profile_id=profile.id)

    if not split:
        mount_versioned_tasks(app, task_store, freeze)

    @app.get('/api/cluster-execution')
    def snapshot():
        return available().snapshot()

    @app.post('/api/cluster-execution/tasks', status_code=202)
    def submit(body: TaskCreate):
        return invoke(available().submit, body.scope, body.run_id, body.handler, body.payload)

    @app.get('/api/cluster-execution/attempts/{attempt_id}')
    def get(attempt_id: str):
        if service is None and history_credential:
            from .ledger.history import archived_detail
            return invoke(archived_detail, history_credential, attempt_id)
        return invoke(available().executor.store.attempt_detail, attempt_id)

    @app.post('/api/cluster-execution/attempts/{attempt_id}/cancel')
    def cancel(attempt_id: str):
        return invoke(available().executor.cancel, attempt_id)

    if not split:
        mount_worker_callbacks(app, '/api/cluster-execution/attempts', lambda: available().executor)
