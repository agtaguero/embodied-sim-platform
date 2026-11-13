"""Read, verify and download previously published model rollouts."""
from fastapi import Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask


class LeasedStreamingResponse(StreamingResponse):
    def __init__(self, stream, **kwargs):
        self.reader=stream
        super().__init__(stream, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            self.reader.close()


def mount_rollout_api(app, service):
    @app.post('/api/data-asset-versions/{version_id}/rollout-check')
    def check(version_id:str): return service.check(version_id)

    @app.get('/api/data-asset-versions/{version_id}/rollout-preview')
    def preview_frame(version_id:str, frame:int=Query(default=0,ge=0,le=600)):
        return service.preview(version_id,frame)

    @app.get('/api/data-asset-versions/{version_id}/rollout-download')
    def archive(version_id:str):
        stream,item=service.open_archive(version_id)
        return LeasedStreamingResponse(stream,media_type='application/zip',headers={
            'Content-Length':str(item['size_bytes']),'ETag':'"'+item['sha256']+'"',
            'Content-Disposition':'attachment; filename="'+item['path']+'"'},background=BackgroundTask(stream.close))

    @app.get('/api/data-asset-versions/{version_id}/rollout-files/{name:path}')
    def read(version_id:str,name:str):
        stream,item=service.open_file(version_id,name)
        return LeasedStreamingResponse(stream,media_type='application/octet-stream',headers={
            'Content-Length':str(item['size_bytes']),'ETag':'"'+item['sha256']+'"',
            'Content-Disposition':'attachment; filename="'+name.rsplit('/',1)[-1]+'"'},background=BackgroundTask(stream.close))
