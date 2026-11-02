"""Fixed-model collection controls and immutable rollout-file reads."""
from typing import Literal
from fastapi import Header, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from .models import ModelGenerationRequest


class LeasedStreamingResponse(StreamingResponse):
    def __init__(self, stream, **kwargs):
        self.reader=stream
        super().__init__(stream, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            self.reader.close()


def mount_model_generation_api(app,service):
    @app.get('/api/model-generation/options')
    def options(): return service.options()

    @app.get('/api/model-generation/plans')
    def plans(page:int=Query(default=1,ge=1), page_size:int=Query(default=50,ge=1,le=100),
              status:Literal['READY','RUNNING','CANCELLING','CANCELLED','COMPLETE','BUDGET_EXHAUSTED','BLOCKED']|None=None,
              archived:bool|None=None, q:str=Query(default='',max_length=200)):
        return service.list_plans(page=page,page_size=page_size,status=status,archived=archived,q=q)

    @app.post('/api/model-generation/preview')
    def preview(request:ModelGenerationRequest): return service.preview(request.model_dump(mode='json'))

    @app.post('/api/model-generation/plans',status_code=201)
    def create(request:ModelGenerationRequest,idempotency_key:str|None=Header(default=None)):
        return service.create_plan(request.model_dump(mode='json'),idempotency_key)

    @app.get('/api/model-generation/plans/{plan_id}')
    def get(plan_id:str): return service.get_plan(plan_id)

    @app.post('/api/model-generation/plans/{plan_id}/execute',status_code=202)
    def execute(plan_id:str,idempotency_key:str|None=Header(default=None)):
        return service.execute_plan(plan_id,idempotency_key)

    @app.post('/api/model-generation/plans/{plan_id}/resume',status_code=202)
    def resume(plan_id:str,idempotency_key:str|None=Header(default=None)):
        return service.resume(plan_id,idempotency_key)

    @app.post('/api/model-generation/plans/{plan_id}/cancel')
    def cancel(plan_id:str): return service.cancel(plan_id)

    @app.post('/api/model-generation/plans/{plan_id}/archive')
    def archive(plan_id:str): return service.archive(plan_id)

    @app.post('/api/data-asset-versions/{version_id}/rollout-check')
    def check(version_id:str): return service.rollouts.check(version_id)

    @app.get('/api/data-asset-versions/{version_id}/rollout-preview')
    def preview_frame(version_id:str, frame:int=Query(default=0,ge=0,le=600)):
        return service.rollouts.preview(version_id,frame)

    @app.get('/api/data-asset-versions/{version_id}/rollout-download')
    def archive(version_id:str):
        stream,item=service.rollouts.open_archive(version_id)
        return LeasedStreamingResponse(stream,media_type='application/zip',headers={
            'Content-Length':str(item['size_bytes']),'ETag':'"'+item['sha256']+'"',
            'Content-Disposition':'attachment; filename="'+item['path']+'"'},background=BackgroundTask(stream.close))

    @app.get('/api/data-asset-versions/{version_id}/rollout-files/{name:path}')
    def read(version_id:str,name:str):
        stream,item=service.rollouts.open_file(version_id,name)
        return LeasedStreamingResponse(stream,media_type='application/octet-stream',headers={
            'Content-Length':str(item['size_bytes']),'ETag':'"'+item['sha256']+'"',
            'Content-Disposition':'attachment; filename="'+name.rsplit('/',1)[-1]+'"'},background=BackgroundTask(stream.close))
