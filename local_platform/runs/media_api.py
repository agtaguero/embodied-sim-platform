"""Bounded media manifests and immutable video artifacts from local workers."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import MAX_RUN_STEPS


VIDEO_NAME = re.compile(r"episode-[0-9]{4}\.mp4\Z")
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_PREVIEW_BYTES = 8 * 1024 * 1024


class Frame(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    file: Literal["preview.jpg"]
    episode: int = Field(ge=1, le=50)
    step: int = Field(ge=0, le=MAX_RUN_STEPS)
    sequence: int = Field(ge=1)


class Clip(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    episode: int = Field(ge=1, le=50)
    file: str = Field(pattern=r"^episode-[0-9]{4}\.mp4$")
    frames: int = Field(ge=1, le=100001)
    fps: float = Field(gt=0, le=240, allow_inf_nan=False)
    duration_seconds: float = Field(gt=0, allow_inf_nan=False)
    width: int = Field(ge=2, le=1920)
    height: int = Field(ge=2, le=1080)


class MediaManifest(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    mode: Literal["none", "preview", "video"]
    status: Literal["disabled", "waiting", "recording", "complete", "interrupted", "error"]
    frame_count: int = Field(ge=0, le=100001)
    latest_frame: Frame | None = None
    clips: list[Clip] = Field(default_factory=list, max_length=50)
    error: str | None = None


def artifact_path(directory: Path, name: str) -> Path:
    path = directory / name
    if path.is_symlink() or path.resolve().parent != directory.resolve():
        raise ValueError("产物路径无效")
    return path


def read_manifest(directory: Path, run: dict, *, require_complete=False, domain_files=None) -> dict:
    mode = run.get("capture_mode", "none")
    if mode == "none":
        return {"mode": mode, "status": "disabled", "frame_count": 0, "clips": []}
    def size(path):
        if domain_files is not None:
            return domain_files.size(path)
        return path.stat().st_size if path.is_file() else 0

    path = artifact_path(directory, "media.json")
    if domain_files is not None:
        domain_files.hydrate(path)
    if not path.is_file():
        if require_complete:
            raise ValueError("本次运行要求画面，执行器未生成媒体记录")
        status = "waiting" if run["status"] in {"queued", "running"} else "interrupted"
        return {"mode": mode, "status": status, "frame_count": 0, "clips": [],
                "error": run.get("error") if status == "interrupted" else None}
    with path.open("rb") as stream:
        content = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("媒体记录超出大小上限")
    manifest = MediaManifest.model_validate(json.loads(content))
    if manifest.mode != mode:
        raise ValueError("媒体模式与冻结配置不一致")
    episodes = [clip.episode for clip in manifest.clips]
    if len(set(episodes)) != len(episodes) or any(ep > run["episodes"] for ep in episodes):
        raise ValueError("视频回合与冻结配置不一致")
    for clip in manifest.clips:
        if clip.file != f"episode-{clip.episode:04d}.mp4":
            raise ValueError("视频文件名与回合不一致")
        video = artifact_path(directory, clip.file)
        if not 0 < size(video) <= 512 * 1024 * 1024:
            raise ValueError("视频文件缺失或大小无效")
        if abs(clip.frames / clip.fps - clip.duration_seconds) > 0.1:
            raise ValueError("视频时间与帧数不一致")
    if manifest.latest_frame:
        frame = manifest.latest_frame
        if frame.episode > run["episodes"] or frame.step > run["max_steps"]:
            raise ValueError("画面位置与冻结配置不一致")
        preview = artifact_path(directory, frame.file)
        if not 0 < size(preview) <= MAX_PREVIEW_BYTES:
            raise ValueError("预览文件缺失或大小无效")
    if require_complete:
        if manifest.status != "complete" or not manifest.latest_frame or manifest.frame_count < 1:
            raise ValueError("画面采集未完成")
        if mode == "video" and sorted(episodes) != list(range(1, run["episodes"] + 1)):
            raise ValueError("录制未覆盖所有回合")
    result = manifest.model_dump(exclude_none=True)
    if run["status"] in {"failed", "cancelled"} and result["status"] not in {"error", "interrupted"}:
        result["status"] = "interrupted"
        result["error"] = run.get("error") or "运行已停止，已完成的回合视频仍可回放。"
    elif run["status"] == "succeeded" and result["status"] != "complete":
        result["status"] = "error"
        result["error"] = "运行已结束，但媒体记录不完整。"
    return result
