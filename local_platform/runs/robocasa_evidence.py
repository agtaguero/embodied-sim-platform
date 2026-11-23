"""Read completed native RoboCasa rollouts before the sequence report is published."""
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from contextlib import contextmanager

from starlette.responses import FileResponse

from local_platform.read_cache import ReadCache

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_TIMESTAMP = re.compile(r"[0-9]{4}(?:-[0-9]{2}){4}")
_TASK = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}")
_CLIP = re.compile(r"rollout_(0|[1-9][0-9]?)_(success|failure)\.mp4")
# Run-list polls repeat this scan for every retained attempt. Reuse a result
# until the request, the attempt directories or any clip entry changes.
_EPISODES = ReadCache(max_entries=512, max_loaders=None)
_SETTLED_NS = 2_000_000_000
_OWNER_FIELDS = ("id", "source_kind", "episodes", "seed", "robocasa_serial_execution_id", "robocasa_serial_stream_id")


@contextmanager
def _directories(parts, parent=None):
    """Pin each directory component; workers can create and replace files while we read."""
    fd = os.open(parts[0], _DIR, dir_fd=parent)
    try:
        for part in parts[1:]:
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read_record(directory, name, limit):
    with os.fdopen(os.open(name, _READ, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise ValueError("Invalid native evidence file")
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("Native evidence changed while being read")
        return json.loads(data)


@contextmanager
def _native(directory, run):
    path = Path(directory).absolute()
    if run.get("source_kind") != "robocasa_serial_native" or path.name != run.get("id") or ".." in path.parts:
        raise ValueError("Invalid native attempt")
    with _directories((*path.parts, "native")) as native:
        yield native


def _request(native, run):
    spec = _read_record(native, "request.json", 4 * 1024**2)
    owner = spec.get("ownership")
    if not isinstance(owner, dict) or not all(owner.get(key) and owner[key] == run.get(field) for key, field in (
        ("run_id", "id"), ("execution_id", "robocasa_serial_execution_id"), ("stream_id", "robocasa_serial_stream_id"),
    )):
        raise ValueError("Native request ownership mismatch")
    config = spec["configuration"]
    tasks = config["tasks"]
    if (config.get("split") != "pretrain" or config.get("eval_seed") != run.get("seed")
            or not isinstance(tasks, list) or not 1 <= len(tasks) <= 50):
        raise ValueError("Invalid native task configuration")
    seen = set()
    for task in tasks:
        name, episodes = task["task_id"], task["episodes"]
        if not isinstance(name, str) or not _TASK.fullmatch(name) or name in seen:
            raise ValueError("Invalid native task identifier")
        if type(episodes) is not int or not 1 <= episodes <= 50:
            raise ValueError("Invalid native episode count")
        seen.add(name)
    if sum(task["episodes"] for task in tasks) != run.get("episodes"):
        raise ValueError("Native request episode count mismatch")
    return spec


def _finalized_mp4(fd):
    # The pinned evaluator calls imageio.mimwrite after each rollout. Its ffmpeg
    # muxer finalizes the mdat length and appends moov on close. Never read mdat.
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return False
    offset, has_media = 0, False
    for _ in range(32):
        header = os.pread(fd, 24, offset)
        if len(header) < 8:
            return False
        length, kind = int.from_bytes(header[:4], "big"), header[4:8]
        prefix = 8
        if length == 1:
            length, prefix = int.from_bytes(header[8:16], "big"), 16
        if length < prefix or offset + length > info.st_size or (offset == 0 and kind != b"ftyp"):
            return False
        if kind == b"mdat" and length > prefix:
            has_media = True
        if kind == b"moov":
            return (has_media and length >= prefix + 8 and header[prefix + 4:prefix + 8] == b"mvhd"
                    and offset + length == info.st_size)
        offset += length
    return False


def _rollouts(directory, run, *, task_filter=None, episode_filter=None, read_errors=None):
    with _native(directory, run) as native:
        offset = 0
        for task in _request(native, run)["configuration"]["tasks"]:
            name, count = task["task_id"], task["episodes"]
            start, offset = offset, offset + count
            if task_filter is not None and task_filter != name:
                continue
            try:
                with _directories(("evals_1.5", "pretrain", name), native) as task_dir:
                    stamps = [entry for entry in os.listdir(task_dir) if _TIMESTAMP.fullmatch(entry)]
                    if len(stamps) != 1:
                        continue
                    with _directories(stamps, task_dir) as clips:
                        candidates = {}
                        for entry in os.listdir(clips):
                            match = _CLIP.fullmatch(entry)
                            if match:
                                candidates.setdefault(int(match[1]), []).append((entry, match[2] == "success"))
                        for index, items in sorted(candidates.items()):
                            if index >= count or len(items) != 1 or (episode_filter is not None and index != episode_filter):
                                continue
                            filename, success = items[0]
                            try:
                                with os.fdopen(os.open(filename, _READ, dir_fd=clips), "rb") as clip:
                                    if _finalized_mp4(clip.fileno()):
                                        yield {"task_id": name, "episode_index": index, "sequence_index": start + index,
                                               "success": success, "video": True}, clip
                            except OSError as exc:
                                if read_errors is not None:
                                    read_errors.append(exc.errno)
            except OSError as exc:
                if read_errors is not None:
                    read_errors.append(exc.errno)


def _lstat(path, times):
    try:
        info = os.lstat(path)
    except OSError as exc:
        return type(exc).__name__
    times.append(max(info.st_mtime_ns, info.st_ctime_ns))
    return info.st_mode, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _tree(path, depth, times):
    """lstat each entry below evals_1.5/pretrain: task, timestamp and clip levels."""
    try:
        with os.scandir(path) as listing:
            entries = sorted(listing, key=lambda entry: entry.name)
    except OSError as exc:
        return type(exc).__name__
    return [(entry.name, _lstat(entry.path, times),
             _tree(entry.path, depth - 1, times) if depth > 1 and entry.is_dir(follow_symlinks=False) else None)
            for entry in entries]


class _IncompleteScan(Exception):
    """Return available progress without storing a transient read as final."""


def _scan(directory, run):
    errors = []
    rows = []
    try:
        rows.extend(row for row, _ in _rollouts(directory, run, read_errors=errors))
    except OSError as exc:
        errors.append(exc.errno)
    except (ValueError, KeyError, TypeError, AttributeError):
        # Missing request and partial worker output are expected during start/cancel.
        return []
    if any(code not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP) for code in errors):
        raise _IncompleteScan(rows)
    return rows


def robocasa_episodes(directory, run):
    attempt = Path(directory).absolute()
    native, times = attempt / "native", []
    evaluations = native / "evals_1.5"
    stamp = [str(attempt), [run.get(field) for field in _OWNER_FIELDS],
             *(_lstat(path, times) for path in (attempt, native, native / "request.json", evaluations, evaluations / "pretrain")),
             _tree(evaluations / "pretrain", 3, times)]
    # A rewrite within one filesystem timestamp tick keeps its stamp (for example
    # the muxer patching mdat on close). Only reuse entries that have settled.
    try:
        if not times or max(times) > time.time_ns() - _SETTLED_NS:
            return _scan(directory, run)
        key = hashlib.sha256(repr(stamp).encode()).hexdigest()
        return [dict(row) for row in _EPISODES.get(key, lambda: _scan(directory, run))]
    except _IncompleteScan as exc:
        return exc.args[0]


class _PinnedVideo(FileResponse):
    def __init__(self, clip, filename):
        self.clip = os.fdopen(os.dup(clip.fileno()), "rb")
        super().__init__(f"/proc/self/fd/{self.clip.fileno()}", media_type="video/mp4",
                         filename=filename, content_disposition_type="inline",
                         headers={"Cache-Control": "private, no-store"})

    async def __call__(self, scope, receive, send):
        try:
            # Stream in this process; an ASGI server must not reopen this descriptor path elsewhere.
            extensions = dict(scope.get("extensions", {}))
            extensions.pop("http.response.pathsend", None)
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            self.clip.close()


def robocasa_video_response(directory, run, task_id, episode_index):
    if isinstance(task_id, str) and _TASK.fullmatch(task_id) and type(episode_index) is int and 0 <= episode_index < 50:
        try:
            for _, clip in _rollouts(directory, run, task_filter=task_id, episode_filter=episode_index):
                return _PinnedVideo(clip, f"{task_id}-{episode_index}.mp4")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    raise ValueError("此回合尚无完整的原生录像")
