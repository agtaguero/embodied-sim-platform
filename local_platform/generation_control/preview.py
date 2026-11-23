"""Bounded playback of the actual recorded observation arrays."""
from __future__ import annotations

import io
import base64

from fastapi import HTTPException, Query
from fastapi.responses import Response
import numpy as np
from PIL import Image

from local_platform.data_assets.dataset import read_episode, read_json
from local_platform.native.content import digest, safe_path
from local_platform.read_cache import ReadCache, file_stamp

MAX_SEGMENT_FRAMES = 16
MAX_PREVIEW_BYTES = 128 * 1024**2


class EpisodePreview:
    def __init__(self, service):
        self.service = service
        self.manifests = ReadCache(max_entries=8, max_bytes=8 * 1024**2,
                                   weight=lambda value: len(str(value)))
        self.episodes = ReadCache(max_entries=8, max_bytes=MAX_PREVIEW_BYTES,
                                 weight=lambda value: sum(array.nbytes for array in value[1].values()))
        self.frames = ReadCache(max_entries=128, max_bytes=16 * 1024**2, weight=len)
        self.segments = ReadCache(max_entries=32, max_bytes=MAX_PREVIEW_BYTES, weight=lambda frames: sum(map(len, frames)))
        self.remote_details = ReadCache(max_entries=8, max_bytes=8 * 1024**2, weight=lambda value: len(str(value)))

    def _remote_inputs(self, dataset_id, episode_id):
        directory = self.service.dataset_directory(dataset_id)
        manifest_path = directory / 'manifest.json'
        manifest_stamp = file_stamp(manifest_path)
        manifest = self.manifests.get((manifest_path, manifest_stamp), lambda: self.service.dataset(dataset_id))
        if manifest.get('id') != dataset_id:
            raise HTTPException(409, '数据集目录与清单身份不一致')
        entry = next((row for row in manifest['episodes'] if row['candidate_id'] == episode_id), None)
        if entry is None:
            raise HTTPException(404, '数据集内不存在此轨迹')
        index_path = safe_path(directory, entry['path'])
        index_stamp = file_stamp(index_path)
        index = self.manifests.get((index_path, index_stamp), lambda: read_json(index_path))
        if index.get('sha256') != entry['sha256'] or index['sha256'] != digest({k: v for k, v in index.items() if k != 'sha256'}):
            raise HTTPException(409, '轨迹索引与冻结数据集身份不一致')
        if index['uncompressed_bytes'] > MAX_PREVIEW_BYTES:
            raise HTTPException(413, '单条轨迹超过网页回放的 128 MiB 解码上限')
        array_path = safe_path(directory, index['array_file'])
        paths = (directory / 'manifest.json', index_path, array_path)
        stamps = (manifest_stamp, index_stamp, file_stamp(array_path))
        if tuple(file_stamp(path) for path in paths) != stamps:
            raise HTTPException(409, '预览期间文件已改变，请重试')
        cluster = self.service.manager.cluster_execution
        profile = cluster.profile_for('dataset.preview', route='dataset_preview')
        key = (str(directory), dataset_id, episode_id, manifest['sha256'], entry['sha256'],
               index['array_sha256'], stamps, profile.sha256)
        inputs = {'dataset/manifest.json': paths[0], 'dataset/' + entry['path']: index_path,
                  'dataset/' + index['array_file']: array_path}
        return key, inputs, paths, stamps, index

    def _remote(self, operation, dataset_id, episode_id, inputs, paths, stamps, *, index=None, field=None, count=None):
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
            if tuple(file_stamp(path) for path in paths) != stamps:
                raise HTTPException(409, '预览期间文件已改变，请重试')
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
            key, inputs, paths, stamps, metadata = self._remote_inputs(dataset_id, episode_id)
            saved = self._import_preview(key, metadata, paths[2])
            if saved:
                return {'metadata': metadata, 'fields': metadata['arrays'], 'frames': metadata['T'] + 1,
                        'image_keys': saved['image_keys']}
            return self.remote_details.get(key, lambda: self._remote('metadata', dataset_id, episode_id, inputs, paths, stamps))
        metadata, arrays = self.load(dataset_id, episode_id)
        return {'metadata': metadata, 'fields': metadata['arrays'], 'frames': metadata['T'] + 1,
                'image_keys': self.image_keys(arrays)}

    def _import_preview(self, key, index, array_path):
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
        if len(saved['frames']) != index['T'] + 1 or file_digest(array_path) != array_sha:
            raise HTTPException(409, '预览与当前轨迹数组不一致')
        return saved

    def _load(self, dataset_id, episode_id):
        directory = self.service.dataset_directory(dataset_id)
        try:
            manifest_path = directory / "manifest.json"
            manifest_stamp = file_stamp(manifest_path)
            manifest = self.manifests.get((str(directory), manifest_stamp), lambda: self.service.dataset(dataset_id))
            entry = next((item for item in manifest["episodes"] if item["candidate_id"] == episode_id), None)
            if entry is None:
                raise HTTPException(404, "数据集内不存在此轨迹")
            index_path = safe_path(directory, entry["path"])
            index_stamp = file_stamp(index_path)
            index = read_json(index_path)
            if index["sha256"] != entry["sha256"] or index["sha256"] != digest({k: v for k, v in index.items() if k != "sha256"}):
                raise ValueError("轨迹索引与数据集摘要不一致")
            if index["uncompressed_bytes"] > MAX_PREVIEW_BYTES:
                raise HTTPException(413, "单条轨迹超过网页回放的 128 MiB 解码上限，请下载后使用读取器查看")
            path = safe_path(directory, index["array_file"])
            stamps = (manifest_stamp, index_stamp, file_stamp(path))
            key = (str(directory), episode_id, stamps)
            def decode():
                value = read_episode(directory, entry["path"], max_bytes=MAX_PREVIEW_BYTES)
                if value[0]["sha256"] != entry["sha256"]:
                    raise ValueError("轨迹索引已改变")
                return value
            value = self.episodes.get(key, decode)
            if stamps != tuple(file_stamp(p) for p in (manifest_path, index_path, path)):
                raise ValueError("预览期间文件已改变，请重试")
            return key, value
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, "数据完整性校验失败：" + str(exc)) from exc

    def load(self, dataset_id, episode_id):
        return self._load(dataset_id, episode_id)[1]

    def frame(self, dataset_id, episode_id, index, field):
        if getattr(getattr(self.service, 'manager', None), 'cluster_execution', None) is not None:
            key, inputs, paths, stamps, metadata = self._remote_inputs(dataset_id, episode_id)
            shape = metadata['arrays'].get(field, {}).get('shape', [])
            if not field.startswith('obs__') or len(shape) != 4 or shape[-1] not in (3, 4):
                raise HTTPException(422, '请选择已记录的 RGB 观测字段')
            if not 0 <= index <= metadata['T']:
                raise HTTPException(422, '观测帧超出轨迹范围')
            saved = self._import_preview(key, metadata, paths[2])
            if saved and saved['field'] == field:
                return base64.b64decode(saved['frames'][index], validate=True)
            per_frame = max(1, shape[1] * shape[2] * shape[3])
            span = max(1, min(MAX_SEGMENT_FRAMES, 8 * 1024**2 // per_frame))
            start = index // span * span
            count = min(span, metadata['T'] + 1 - start)
            frames = self.segments.get((key, start, field), lambda: self._remote('frames', dataset_id, episode_id,
                inputs, paths, stamps, index=start, field=field, count=count))
            return frames[index - start]
        key, (metadata, arrays) = self._load(dataset_id, episode_id)
        if field not in self.image_keys(arrays):
            raise HTTPException(422, "请选择已记录的 RGB 观测字段")
        if index > metadata["T"]:
            raise HTTPException(422, "观测帧超出轨迹范围")
        def encode():
            stream = io.BytesIO()
            Image.fromarray(arrays[field][index]).save(stream, format="PNG")
            return stream.getvalue()
        return self.frames.get((key, index, field), encode)

    @staticmethod
    def image_keys(arrays):
        return [name for name, value in arrays.items() if name.startswith("obs__") and
                value.dtype == np.uint8 and value.ndim == 4 and value.shape[-1] in {3, 4} and
                1 <= value.shape[1] <= 4096 and 1 <= value.shape[2] <= 4096]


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
