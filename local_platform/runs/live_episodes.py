"""Display completed native episodes before publication of the attempt result."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from contextlib import contextmanager

from .native_files import _directories, _finalized_mp4, _PinnedVideo, _read_record, _READ

_JOURNALS = {"libero_native", "robotwin_serial_native", "simpler_native"}
_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError)
_MAX_BYTES = 4 * 1024**2


@contextmanager
def _owned(root, run):
    identifier = run["id"]
    if not re.fullmatch(r"[a-f0-9]{16}", identifier):
        raise ValueError("Invalid run identifier")
    with _directories((*Path(root).absolute().parts, identifier, "native")) as directory:
        namespace = run["source_kind"].removesuffix("_native")
        owner = _read_record(directory, "processes.json", 64 * 1024)["context"]
        if (owner.get("run_id") != identifier or not owner.get("execution_id") or not owner.get("stream_id")
                or owner["execution_id"] != run.get(namespace + "_execution_id")
                or owner["stream_id"] != run.get(namespace + "_stream_id")):
            raise ValueError("Native evidence belongs to another attempt")
        yield directory


def _journal(directory, run):
    rows = []
    with os.fdopen(os.open("live-episodes.jsonl", _READ, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_BYTES:
            raise ValueError("Invalid episode journal")
        for line in stream.read(info.st_size).splitlines(keepends=True):
            if not line.endswith(b"\n"):
                break
            row = json.loads(line)
            if (row.get("run_id") != run["id"] or row.get("sequence_index") != len(rows)
                    or not isinstance(row.get("task_id"), str) or not row["task_id"]
                    or type(row.get("episode_index")) is not int or not 0 <= row["episode_index"] < run["episodes"]
                    or type(row.get("success")) is not bool or len(rows) >= run["episodes"]):
                raise ValueError("Invalid completed episode")
            video = row.get("video")
            rows.append({**row, "videos": {video["camera"]: video} if video else {}})
    return rows


def _dojo(directory, run, include_videos):
    from local_platform.robodojo.results import CAMERAS
    task = run["task_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_]+", task):
        raise ValueError("Invalid RoboDojo task")
    parts = ("eval_result", "RoboDojo", task, "Pi_05", "arx_x5", f"{run['seed']}_sim-platform", run["id"])
    with _directories(parts, directory) as dest:
        result = _read_record(dest, "_result.json", _MAX_BYTES)
        count, details = result["eval_time"], result["details"]
        if (type(count) is not int or not 0 <= count <= run["episodes"] or
                set(details) != {str(i) for i in range(count)}):
            raise ValueError("Invalid RoboDojo episode count")
        for i in range(count):
            success = details[str(i)]["success"]
            if type(success) is not bool:
                raise ValueError("Missing RoboDojo outcome")
            videos = {}
            for camera in CAMERAS if include_videos else ():
                name = f"episode_{i:07d}_{camera}_{'success' if success else 'fail'}.mp4"
                if _closed_clip(dest, name):
                    videos[camera] = {"path": "/".join((*parts, name))}
            yield {"task_id": task, "episode_index": i, "success": success, "videos": videos}


def _closed_clip(directory, name):
    try:
        with os.fdopen(os.open(name, _READ, dir_fd=directory), "rb") as stream:
            return _finalized_mp4(stream.fileno())
    except OSError:
        return False


def _maniskill(directory, run, include_videos):
    task = run["task_id"]
    try:
        with _directories(("test_videos",), directory) as videos:
            metadata = _read_record(videos, "trajectory.json", _MAX_BYTES)
            if metadata["env_info"]["env_id"] != task or len(metadata["episodes"]) > run["episodes"]:
                raise ValueError("Unexpected ManiSkill trajectory")
            for i, row in enumerate(metadata["episodes"]):
                if (row["episode_id"] != i or row["elapsed_steps"] != run["max_steps"]
                        or type(row["success"]) is not bool):
                    raise ValueError("Invalid ManiSkill episode")
                video = {"path": f"test_videos/{i}.mp4"} if include_videos and _closed_clip(videos, f"{i}.mp4") else None
                yield {"task_id": task, "episode_index": i, "success": row["success"],
                       "videos": {"native_render": video} if video else {}}
        return
    except FileNotFoundError:
        pass
    # The visual evaluator atomically closes each separate episode record.
    for i in range(run["episodes"]):
        try:
            row = _read_record(directory, f"episode-{i}.json", 8192)
        except FileNotFoundError:
            break
        if row["episode_index"] != i or row["steps"] != run["max_steps"] or type(row["success_at_end"]) is not bool:
            raise ValueError("Invalid ManiSkill visual episode")
        yield {"task_id": task, "episode_index": i, "success": row["success_at_end"],
               "videos": {"native_render": {"path": f"{i}.mp4"}} if include_videos and _closed_clip(directory, f"{i}.mp4") else {}}


def _rows(directory, run, *, include_videos):
    if run["source_kind"] in _JOURNALS:
        try:
            return _journal(directory, run)
        except FileNotFoundError:
            return []
    if run["source_kind"] == "robodojo_native":
        return list(_dojo(directory, run, include_videos))
    if run["source_kind"] == "maniskill_native":
        return list(_maniskill(directory, run, include_videos))
    return []


def live_progress(root, run, *, detail):
    try:
        with _owned(root, run) as directory:
            rows = _rows(directory, run, include_videos=detail)
            result = {"completed_episodes": len(rows)}
            if detail and rows:
                result["native_episodes"] = []
                for sequence, row in enumerate(rows):
                    urls = {camera: f"/api/runs/{run['id']}/live-videos/{sequence}/{camera}" for camera in row["videos"]}
                    result["native_episodes"].append({"episode_index": row["episode_index"], "task_id": row["task_id"],
                        "success": row["success"], "video_urls": urls, "video_url": next(iter(urls.values()), None)})
            if detail and run["source_kind"] == "libero_native" and run["status"] == "running":
                try:
                    current = _read_record(directory, "live-step.json", 8192)
                    if (current.get("run_id") == run["id"] and len(rows) == current["sequence_index"] < run["episodes"]
                            and isinstance(current["task_id"], str) and type(current["episode_index"]) is int
                            and type(current["step"]) is int and 0 <= current["step"] <= run["max_steps"]):
                        result["current_episode"] = {k: current[k] for k in ("task_id", "episode_index", "step")}
                except _ERRORS:
                    pass
            return result
    except _ERRORS:
        return {"completed_episodes": 0}


def live_video(root, run, sequence, camera):
    try:
        if not 0 <= sequence < run["episodes"] or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", camera):
            raise ValueError("Invalid episode or camera")
        with _owned(root, run) as directory:
            rows = _rows(directory, run, include_videos=True)
            if sequence >= len(rows):
                raise ValueError("Episode is not complete")
            video = rows[sequence]["videos"][camera]
            path = Path(video["path"])
            if path.is_absolute() or ".." in path.parts or path.suffix != ".mp4":
                raise ValueError("Invalid native video path")
            with _directories((".", *path.parts[:-1]), directory) as parent:
                with os.fdopen(os.open(path.name, _READ, dir_fd=parent), "rb") as clip:
                    info = os.fstat(clip.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Invalid native clip")
                    if "sha256" in video:
                        if info.st_size != video["size_bytes"]:
                            raise ValueError("Video size changed")
                        checksum = hashlib.sha256()
                        for block in iter(lambda: clip.read(1024**2), b""):
                            checksum.update(block)
                        if checksum.hexdigest() != video["sha256"]:
                            raise ValueError("Video content changed")
                    elif not _finalized_mp4(clip.fileno()):
                        raise ValueError("Video is not complete")
                    return _PinnedVideo(clip, path.name)
    except _ERRORS as exc:
        raise ValueError("此回合尚无完整的原生录像") from exc
