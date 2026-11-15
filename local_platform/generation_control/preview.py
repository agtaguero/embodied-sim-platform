"""Bounded playback of the actual recorded observation arrays."""
from __future__ import annotations

import io

from fastapi import HTTPException, Query
from fastapi.responses import Response
import numpy as np
from PIL import Image

from local_platform.data_assets.dataset import digest, read_episode, read_json, safe_path
from local_platform.read_cache import ReadCache, file_stamp

MAX_PREVIEW_BYTES = 128 * 1024**2


class EpisodePreview:
    def __init__(self, service):
        self.service = service
        self.manifests = ReadCache(max_entries=8, max_bytes=8 * 1024**2,
                                   weight=lambda value: len(str(value)))
        self.episodes = ReadCache(max_entries=8, max_bytes=MAX_PREVIEW_BYTES,
                                 weight=lambda value: sum(array.nbytes for array in value[1].values()))
        self.frames = ReadCache(max_entries=128, max_bytes=16 * 1024**2, weight=len)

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
        metadata, arrays = preview.load(dataset_id, episode_id)
        return {"metadata": metadata, "fields": metadata["arrays"], "frames": metadata["T"] + 1,
                "image_keys": preview.image_keys(arrays)}

    @app.get("/api/datasets/{dataset_id}/episodes/{episode_id}/frame")
    def frame(dataset_id: str, episode_id: str, index: int = Query(default=0, ge=0),
              field: str = Query(min_length=1, max_length=100)):
        return Response(preview.frame(dataset_id, episode_id, index, field), media_type="image/png",
                        headers={"Cache-Control": "no-store"})
