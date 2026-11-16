"""Control-plane routes and authenticated Pod callbacks."""
from __future__ import annotations

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .models import AttemptConflict, AttemptFenced, ClusterUnavailable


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


def mount_cluster_execution_api(app, service):
    def available():
        if service is None:
            raise HTTPException(503, '尚未配置 Kubernetes 资源池')
        return service

    def invoke(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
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

    @app.get('/api/cluster-execution')
    def snapshot():
        return available().snapshot()

    @app.post('/api/cluster-execution/tasks', status_code=202)
    def submit(body: TaskCreate):
        return invoke(available().submit, body.scope, body.run_id, body.handler, body.payload)

    @app.get('/api/cluster-execution/attempts/{attempt_id}')
    def get(attempt_id: str):
        return invoke(available().executor.store.get, attempt_id)

    @app.post('/api/cluster-execution/attempts/{attempt_id}/cancel')
    def cancel(attempt_id: str):
        return invoke(available().executor.cancel, attempt_id)

    @app.post('/api/cluster-execution/attempts/{attempt_id}/start')
    def start(attempt_id: str, body: WorkerStart, authorization: str | None = Header(default=None)):
        return invoke(available().executor.start_worker, attempt_id,
                      **identity(body, authorization), evidence=body.evidence)

    @app.post('/api/cluster-execution/attempts/{attempt_id}/heartbeat')
    def heartbeat(attempt_id: str, body: WorkerHeartbeat, authorization: str | None = Header(default=None)):
        return invoke(available().executor.heartbeat, attempt_id, **identity(body, authorization), evidence=body.evidence)

    @app.post('/api/cluster-execution/attempts/{attempt_id}/result')
    def result(attempt_id: str, body: WorkerResult, authorization: str | None = Header(default=None)):
        return invoke(available().executor.publish, attempt_id, **identity(body, authorization), result=body.result)
