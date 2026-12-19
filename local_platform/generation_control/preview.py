"""Keep observation decoding on the worker and request only the selected episode."""
from __future__ import annotations

import base64

from fastapi import HTTPException, Query
from fastapi.responses import Response

from local_platform.data_assets.episode_preview import MAX_PREVIEW_BYTES, MAX_SEGMENT_FRAMES, RecordedEpisode
from local_platform.native.content import digest
from local_platform.read_cache import ReadCache
from .preview_sources import PreviewInputs, array_path, preview_errors


class EpisodePreview(RecordedEpisode):
    def __init__(self, service):
        super().__init__(service)
        self.segments = ReadCache(max_entries=32, max_bytes=MAX_PREVIEW_BYTES, weight=lambda frames: sum(map(len, frames)))
        self.remote_details = ReadCache(max_entries=8, max_bytes=8 * 1024**2, weight=lambda value: len(str(value)))

    def _remote_inputs(self, dataset_id, episode_id):
        with preview_errors():
            files = PreviewInputs(self.service, dataset_id, self.manifests)
            manifest = files.document("manifest.json")
            if manifest["id"] != dataset_id:
                raise HTTPException(409, "数据集目录与清单身份不一致")
            entry = next((row for row in manifest["episodes"] if row["candidate_id"] == episode_id), None)
            if entry is None:
                raise HTTPException(404, "数据集内不存在此轨迹")
            index = files.document(entry["path"])
            if (index["candidate_id"] != episode_id or index["sha256"] != entry["sha256"]
                    or index["sha256"] != digest({k: v for k, v in index.items() if k != "sha256"})):
                raise HTTPException(409, "轨迹索引与冻结数据集身份不一致")
            if type(index["uncompressed_bytes"]) is not int or not 0 < index["uncompressed_bytes"] <= MAX_PREVIEW_BYTES:
                raise HTTPException(413, "单条轨迹超过网页回放的 128 MiB 解码上限，请下载后使用读取器查看")
            files.select_array(index)
        cluster = self.service.manager.cluster_execution
        profile = cluster.profile_for("dataset.preview", route="dataset_preview")
        key = (str(files.directory), dataset_id, episode_id, manifest["sha256"], entry["sha256"],
               index["array_sha256"], tuple(files.stamps.items()), profile.sha256)
        return key, files, index

    def _remote(self, operation, dataset_id, episode_id, sources, **segment):
        with sources.stage() as inputs:
            return self._run_remote(operation, dataset_id, episode_id, inputs, **segment)

    def _run_remote(self, operation, dataset_id, episode_id, inputs, *, index=None, field=None, count=None):
        import uuid
        from local_platform.cluster_execution.runner import RemoteWorkerRunner
        invocation = {'operation': operation, 'directory': {'$input': 'dataset'},
                      'dataset_id': dataset_id, 'episode_id': episode_id}
        if operation == 'frames':
            invocation.update(index=index, field=field, count=count)
        cluster = self.service.manager.cluster_execution
        verified = RemoteWorkerRunner(cluster).run('dataset_preview', 'preview-' + uuid.uuid4().hex,
            'dataset.preview', invocation, inputs=inputs, route='dataset_preview', cancelled=self.service.stop.is_set)
        try:
            if operation == 'metadata':
                verified.assert_current()
                return verified.result['preview']
            import hashlib
            if verified.result.get('start') != index or verified.result.get('count') != count:
                raise HTTPException(409, '预览分段与请求不一致')
            files = {row['path']: row for row in verified.manifest['files']}
            frames, total = [], 0
            for number in range(index, index + count):
                name = f'frame-{number}.png'
                expected = files.get(name)
                path = verified.path(name)
                size = path.stat().st_size
                total += size
                if total > MAX_PREVIEW_BYTES:
                    raise HTTPException(413, '预览图像超过有界大小')
                if not expected or size != expected['size_bytes']:
                    raise HTTPException(409, '预览图像读回大小变化')
                raw = path.read_bytes()
                if len(raw) != size or hashlib.sha256(raw).hexdigest() != expected['sha256']:
                    raise HTTPException(409, '预览图像读回摘要变化')
                frames.append(raw)
            verified.assert_current()
            return frames
        finally:
            try:
                verified.handle.cleanup_inputs()
            finally:
                verified.close()

    def details(self, dataset_id, episode_id):
        if getattr(getattr(self.service, 'manager', None), 'cluster_execution', None) is not None:
            key, sources, metadata = self._remote_inputs(dataset_id, episode_id)
            saved = self._import_preview(key, metadata, sources.array)
            if saved:
                return {'metadata': metadata, 'fields': metadata['arrays'], 'frames': metadata['T'] + 1,
                        'image_keys': saved['image_keys']}
            return self.remote_details.get(key, lambda: self._remote('metadata', dataset_id, episode_id, sources))
        return super().details(dataset_id, episode_id)

    def _import_preview(self, key, index, array):
        requests = getattr(self.service, 'import_requests', None)
        if requests is None:
            return None
        from local_platform.cluster_execution.models import document_digest
        from local_platform.native.content import file_digest
        _, dataset, episode, manifest_sha, index_sha, array_sha, _, profile_sha = key
        receipt = requests.preview(dataset)
        if not receipt or receipt['profile_sha256'] != profile_sha:
            return None
        saved = receipt['content']
        if receipt['sha256'] != document_digest(saved):
            raise HTTPException(409, '导入时封存的预览摘要已改变')
        if (saved['episode_id'], saved['dataset_sha256'], saved['index_sha256'], saved['array_sha256']) != (
                episode, manifest_sha, index_sha, array_sha):
            return None
        with array_path(array) as path:
            if len(saved['frames']) != index['T'] + 1 or file_digest(path) != array_sha:
                raise HTTPException(409, '预览与当前轨迹数组不一致')
        return saved

    def frame(self, dataset_id, episode_id, index, field):
        if getattr(getattr(self.service, 'manager', None), 'cluster_execution', None) is not None:
            key, sources, metadata = self._remote_inputs(dataset_id, episode_id)
            shape = metadata['arrays'].get(field, {}).get('shape', [])
            if not field.startswith('obs__') or len(shape) != 4 or shape[-1] not in (3, 4):
                raise HTTPException(422, '请选择已记录的 RGB 观测字段')
            if not 0 <= index <= metadata['T']:
                raise HTTPException(422, '观测帧超出轨迹范围')
            saved = self._import_preview(key, metadata, sources.array)
            if saved and saved['field'] == field:
                return base64.b64decode(saved['frames'][index], validate=True)
            per_frame = max(1, shape[1] * shape[2] * shape[3])
            span = max(1, min(MAX_SEGMENT_FRAMES, 8 * 1024**2 // per_frame))
            start = index // span * span
            count = min(span, metadata['T'] + 1 - start)
            frames = self.segments.get((key, start, field), lambda: self._remote('frames', dataset_id, episode_id,
                sources, index=start, field=field, count=count))
            return frames[index - start]
        return super().frame(dataset_id, episode_id, index, field)


def mount_preview_api(app, service):
    preview = EpisodePreview(service)

    @app.get("/api/datasets/{dataset_id}/episodes/{episode_id}")
    def episode(dataset_id: str, episode_id: str):
        return preview.details(dataset_id, episode_id)

    @app.get("/api/datasets/{dataset_id}/episodes/{episode_id}/frame")
    def frame(dataset_id: str, episode_id: str, index: int = Query(default=0, ge=0),
              field: str = Query(min_length=1, max_length=100)):
        return Response(preview.frame(dataset_id, episode_id, index, field), media_type="image/png",
                        headers={"Cache-Control": "no-store"})
