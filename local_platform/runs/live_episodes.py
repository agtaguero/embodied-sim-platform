"""Display completed native episodes before publication of the attempt result."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from contextlib import contextmanager
from itertools import islice
from threading import Lock

from local_platform.native.serde import digest
from local_platform.read_cache import ReadCache
from .native_files import EvidenceChanged, _directories, _file_identity, _finalized_mp4, _PinnedVideo, _read_record, _READ

_JOURNALS = {"libero_native", "robotwin_serial_native", "simpler_native"}
ARCHIVE = "archived-episodes.json"
ARCHIVE_LIMIT = 8 * 1024**2
_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError)
_MAX_BYTES = 4 * 1024**2
_RECORDS = ReadCache(max_entries=1024, max_bytes=32 * 1024**2, weight=lambda record: record[1])
_CLIP_DIGESTS = ReadCache(max_entries=512)
_RECENT = ReadCache(max_entries=16)


class _LastRecord:
    def __init__(self):
        self.lock = Lock()
        self.value = None


def _last_record(directory, filename, run):
    scope = os.fstat(directory)
    namespace = run["source_kind"].removesuffix("_native")
    key = (scope.st_dev, scope.st_ino, filename, run["id"], run[namespace + "_execution_id"], run[namespace + "_stream_id"])
    return _RECENT.get(key, _LastRecord)


def _aggregate(directory, filename, run, allow_previous):
    def read():
        return _read_record(directory, filename, _MAX_BYTES, cache=_RECORDS)
    if not allow_previous:
        return read(), None
    # Only the verified attempt can reuse a snapshot while the evaluator
    # rewrites its aggregate in place. Media reads always use the current file.
    previous = _last_record(directory, filename, run)
    with previous.lock:
        try:
            previous.value = read()
        except (json.JSONDecodeError, EvidenceChanged, UnicodeDecodeError) as error:
            if previous.value is None:
                raise
            return previous.value, error
        return previous.value, None


@contextmanager
def _owned(root, run):
    identifier = run["id"]
    if not re.fullmatch(r"[a-f0-9]{16}", identifier):
        raise ValueError("Invalid run identifier")
    with _directories((*Path(root).absolute().parts, identifier, "native")) as directory:
        namespace = run["source_kind"].removesuffix("_native")
        owner = _read_record(directory, "processes.json", 64 * 1024, cache=_RECORDS)["context"]
        if (owner.get("run_id") != identifier or not owner.get("execution_id") or not owner.get("stream_id")
                or owner["execution_id"] != run.get(namespace + "_execution_id")
                or owner["stream_id"] != run.get(namespace + "_stream_id")):
            raise ValueError("Native evidence belongs to another attempt")
        yield directory


def _journal_lines(data):
    rows = []
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        try:
            rows.append(json.loads(line))
        except (ValueError, RecursionError) as error:
            return rows, str(error)
    return rows, None


def _journal(directory, run):
    rows, error = _read_record(directory, "live-episodes.jsonl", _MAX_BYTES, cache=_RECORDS,
                               decode=_journal_lines, append_only=True)
    for index, row in enumerate(rows):
        if (row.get("run_id") != run["id"] or row.get("sequence_index") != index
                or not isinstance(row.get("task_id"), str) or not row["task_id"]
                or type(row.get("episode_index")) is not int or not 0 <= row["episode_index"] < run["episodes"]
                or type(row.get("success")) is not bool or index >= run["episodes"]):
            raise ValueError("Invalid completed episode")
        video = row.get("video")
        yield {**row, "videos": {video["camera"]: video} if video else {}}
    if error:
        raise ValueError(error)


def _dojo(directory, run, include_videos, allow_previous):
    from local_platform.robodojo.results import CAMERAS
    task = run["task_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_]+", task):
        raise ValueError("Invalid RoboDojo task")
    parts = ("eval_result", "RoboDojo", task, "Pi_05", "arx_x5", f"{run['seed']}_sim-platform", run["id"])
    with _directories(parts, directory) as dest:
        result, error = _aggregate(dest, "_result.json", run, allow_previous)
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
        if error:
            raise error


def _closed_clip(directory, name):
    try:
        with os.fdopen(os.open(name, _READ, dir_fd=directory), "rb") as stream:
            return _finalized_mp4(stream.fileno())
    except OSError:
        return False


def _maniskill(directory, run, include_videos, allow_previous):
    task = run["task_id"]
    try:
        with _directories(("test_videos",), directory) as videos:
            metadata, error = _aggregate(videos, "trajectory.json", run, allow_previous)
            if metadata["env_info"]["env_id"] != task or len(metadata["episodes"]) > run["episodes"]:
                raise ValueError("Unexpected ManiSkill trajectory")
            for i, row in enumerate(metadata["episodes"]):
                if (row["episode_id"] != i or row["elapsed_steps"] != run["max_steps"]
                        or type(row["success"]) is not bool):
                    raise ValueError("Invalid ManiSkill episode")
                video = {"path": f"test_videos/{i}.mp4"} if include_videos and _closed_clip(videos, f"{i}.mp4") else None
                yield {"task_id": task, "episode_index": i, "success": row["success"],
                       "videos": {"native_render": video} if video else {}}
            if error:
                raise error
        return
    except FileNotFoundError:
        pass
    # The visual evaluator atomically closes each separate episode record.
    for i in range(run["episodes"]):
        try:
            row = _read_record(directory, f"episode-{i}.json", 8192, cache=_RECORDS)
        except FileNotFoundError:
            break
        if row["episode_index"] != i or row["steps"] != run["max_steps"] or type(row["success_at_end"]) is not bool:
            raise ValueError("Invalid ManiSkill visual episode")
        yield {"task_id": task, "episode_index": i, "success": row["success_at_end"],
               "videos": {"native_render": {"path": f"{i}.mp4"}} if include_videos and _closed_clip(directory, f"{i}.mp4") else {}}


def _rows(directory, run, *, include_videos, allow_previous=False):
    if run["source_kind"] in _JOURNALS:
        try:
            yield from _journal(directory, run)
        except FileNotFoundError:
            return  # A control step can precede the first completed episode.
    elif run["source_kind"] == "robodojo_native":
        yield from _dojo(directory, run, include_videos, allow_previous)
    elif run["source_kind"] == "maniskill_native":
        yield from _maniskill(directory, run, include_videos, allow_previous)


def _current_episode(directory, run, completed):
    previous = _last_record(directory, "live-step.json", run)
    with previous.lock:
        try:
            current = _read_record(directory, "live-step.json", 8192, cache=_RECORDS)
        except (OSError, ValueError, RecursionError):
            current = previous.value
        if (isinstance(current, dict) and current.get("run_id") == run["id"]
                and completed == current.get("sequence_index") < run["episodes"]
                and isinstance(current.get("task_id"), str) and type(current.get("episode_index")) is int
                and type(current.get("step")) is int and 0 <= current["step"] <= run["max_steps"]):
            previous.value = current
            return {k: current[k] for k in ("task_id", "episode_index", "step")}
    return None


def archive_binding(run, evidence_digest):
    """Bind the display copy to this attempt without retaining a process registry."""
    namespace = run["source_kind"].removesuffix("_native")
    return digest(["native-episode-history.v1", run["source_kind"], run["id"],
                   run[namespace + "_execution_id"], run[namespace + "_stream_id"],
                   run["status"], run.get("task_id"), run["episodes"], run.get("seed"), run.get("max_steps"),
                   run.get("execution_binding"), evidence_digest])


def completed_rows(root, run):
    """Freeze only the completed prefix. Never reuse a poller's previous observation."""
    with _owned(root, run) as directory:
        yield from _rows(directory, run, include_videos=True)


def _decode_archive(data):
    record = json.loads(data)
    return record, digest(record["evidence"])


def _archived_rows(directory, run):
    record, checksum = _read_record(directory, ARCHIVE, ARCHIVE_LIMIT, cache=_RECORDS, decode=_decode_archive)
    evidence = record["evidence"]
    if (record["binding"] != archive_binding(run, checksum) or not isinstance(evidence["episodes"], list)
            or len(evidence["episodes"]) > run["episodes"]):
        raise ValueError("Archived evidence differs from the recorded attempt")
    yield from evidence["episodes"]
    if evidence["incomplete"]:
        raise ValueError("Invalid record after completed episodes")


@contextmanager
def _history(root, run, files, *, include_videos, allow_previous=False):
    native = Path(root) / run["id"] / "native"
    if (run["status"] in {"failed", "cancelled"} and not (run.get("result") or {}).get("cases")
            and re.fullmatch(r"[a-f0-9]{16}", run["id"])
            and (files is not None or not os.path.lexists(native / "processes.json"))):
        if files is not None and not files.hydrate(native / ARCHIVE, max_bytes=ARCHIVE_LIMIT):
            raise FileNotFoundError(ARCHIVE)
        with _directories(native.absolute().parts) as directory:
            yield directory, _archived_rows(directory, run)
    else:
        with _owned(root, run) as directory:
            yield directory, _rows(directory, run, include_videos=include_videos, allow_previous=allow_previous)


def live_progress(root, run, *, detail, domain_files=None):
    result = {"completed_episodes": 0}
    try:
        with _history(root, run, domain_files, include_videos=detail, allow_previous=True) as (directory, rows):
            for sequence, row in enumerate(rows):
                if detail:
                    urls = {camera: f"/api/runs/{run['id']}/live-videos/{sequence}/{camera}" for camera in row["videos"]}
                    result.setdefault("native_episodes", []).append({"episode_index": row["episode_index"], "task_id": row["task_id"],
                        "success": row["success"], "video_urls": urls, "video_url": next(iter(urls.values()), None)})
                result["completed_episodes"] += 1
            if detail and run["source_kind"] == "libero_native" and run["status"] == "running":
                current = _current_episode(directory, run, result["completed_episodes"])
                if current is not None:
                    result["current_episode"] = current
    except FileNotFoundError:
        pass  # Workers create the registry, journal and first result at different stages.
    except _ERRORS as error:
        result["progress_error"] = f"读取原生回合进度失败：{error}"
    return result


def live_video(root, run, sequence, camera, *, domain_files=None):
    try:
        if not 0 <= sequence < run["episodes"] or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", camera):
            raise ValueError("Invalid episode or camera")
        with _history(root, run, domain_files, include_videos=True) as (directory, rows):
            row = next(islice(rows, sequence, None), None)
            if row is None:
                raise ValueError("Episode is not complete")
            video = row["videos"][camera]
            path = Path(video["path"])
            if path.is_absolute() or ".." in path.parts or path.suffix != ".mp4":
                raise ValueError("Invalid native video path")
            if domain_files is not None and run["status"] in {"failed", "cancelled"}:
                if not domain_files.hydrate(Path(root) / run["id"] / "native" / path, max_bytes=video["size_bytes"]):
                    raise ValueError("Missing archived video")
            with _directories((".", *path.parts[:-1]), directory) as parent:
                with os.fdopen(os.open(path.name, _READ, dir_fd=parent), "rb") as clip:
                    info = os.fstat(clip.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Invalid native clip")
                    if "sha256" in video:
                        if info.st_size != video["size_bytes"]:
                            raise ValueError("Video size changed")
                        stamp = _file_identity(info)
                        def checksum():
                            digest = hashlib.sha256()
                            for block in iter(lambda: clip.read(1024**2), b""):
                                digest.update(block)
                            if _file_identity(os.fstat(clip.fileno())) != stamp:
                                raise ValueError("Video changed while being verified")
                            return digest.hexdigest()
                        if (_CLIP_DIGESTS.get(stamp, checksum) != video["sha256"]
                                or _file_identity(os.fstat(clip.fileno())) != stamp):
                            raise ValueError("Video content changed")
                    elif not _finalized_mp4(clip.fileno()):
                        raise ValueError("Video is not complete")
                    return _PinnedVideo(clip, path.name)
    except _ERRORS as exc:
        raise ValueError("此回合尚无完整的原生录像") from exc
