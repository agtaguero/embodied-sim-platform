"""Read completed native RoboCasa rollouts before the sequence report is published."""
import errno
import hashlib
import os
from pathlib import Path
import re
import time
from contextlib import contextmanager

from .native_files import _directories, _finalized_mp4, _PinnedVideo, _read_record, _READ

from local_platform.read_cache import ReadCache

_TIMESTAMP = re.compile(r"[0-9]{4}(?:-[0-9]{2}){4}")
_TASK = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}")
# Run-list polls repeat this scan for every retained attempt. Reuse a result
# until the request, the attempt directories or any clip entry changes.
_EPISODES = ReadCache(max_entries=512, max_loaders=None)
_FIRST_SEEN = ReadCache(max_entries=512)
_SETTLED_NS = 2_000_000_000
_OWNER_FIELDS = ("id", "source_kind", "episodes", "seed", "robocasa_serial_execution_id", "robocasa_serial_stream_id")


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


def _timestamp(directory):
    # The native evaluator writes one timestamp directory for this task.
    stamp = None
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index >= 256:
                return None
            if _TIMESTAMP.fullmatch(entry.name):
                if stamp is not None:
                    return None
                stamp = entry.name
    return stamp


def _clips(directory, count, episode=None, read_errors=None):
    indices = range(count) if episode is None else (episode,) if 0 <= episode < count else ()
    for index in indices:
        found = []
        for suffix in ("success", "failure"):
            name = f"rollout_{index}_{suffix}.mp4"
            try:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as exc:
                if read_errors is None:
                    raise
                read_errors.append(exc.errno)
                break
            found.append((name, suffix == "success", info))
        else:
            if len(found) == 1:
                yield index, *found[0]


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
                    stamp = _timestamp(task_dir)
                    if stamp is None:
                        continue
                    with _directories((stamp,), task_dir) as clips:
                        for index, filename, success, _ in _clips(clips, count, episode_filter, read_errors):
                            try:
                                with os.fdopen(os.open(filename, _READ, dir_fd=clips), "rb") as clip:
                                    if _finalized_mp4(clip.fileno()):
                                        yield {"task_id": name, "episode_index": index, "sequence_index": start + index,
                                               "success": success, "video": True}, clip
                                    elif read_errors is not None:
                                        read_errors.append('unfinished')
                            except OSError as exc:
                                if read_errors is not None:
                                    read_errors.append(exc.errno)
            except OSError as exc:
                if read_errors is not None:
                    read_errors.append(exc.errno)


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _settled_stamp(attempt, run):
    # Only visit the pinned attempt and names declared in its owned request.
    with _native(attempt, run) as native:
        stamp = [str(attempt), [run.get(field) for field in _OWNER_FIELDS]]
        for info in (os.fstat(native), os.stat("request.json", dir_fd=native, follow_symlinks=False)):
            recorded = _file_identity(info)
            stamp.append(recorded)
        tasks = _request(native, run)["configuration"]["tasks"]
        with _directories(("evals_1.5", "pretrain"), native) as split:
            recorded = _file_identity(os.fstat(split))
            stamp.append(recorded)
            for task in tasks:
                name = task["task_id"]
                try:
                    with _directories((name,), split) as task_dir:
                        info = _file_identity(os.fstat(task_dir))
                        timestamp = _timestamp(task_dir)
                        stamp.append((name, info, timestamp))
                        if timestamp is None:
                            continue
                        with _directories((timestamp,), task_dir) as clips:
                            info = _file_identity(os.fstat(clips))
                            stamp.append(info)
                            for index, filename, _, info in _clips(clips, task["episodes"]):
                                recorded = _file_identity(info)
                                stamp.append((index, filename, recorded))
                except FileNotFoundError:
                    continue
        # Only the interval between observations is local; a volume may use another clock.
        fingerprint = hashlib.sha256(repr(stamp).encode()).hexdigest()
        observed = _FIRST_SEEN.get(fingerprint, time.monotonic_ns)
        return fingerprint if time.monotonic_ns() - observed >= _SETTLED_NS else None


class _IncompleteScan(Exception):
    """Return available progress without storing a transient read as final."""


def _scan(directory, run, *, settled=False):
    errors = []
    rows = []
    try:
        rows.extend(row for row, _ in _rollouts(directory, run, read_errors=errors))
    except OSError as exc:
        errors.append(exc.errno)
    except (ValueError, KeyError, TypeError, AttributeError):
        # Missing request and partial worker output are expected during start/cancel.
        return []
    if settled:
        errors = [code for code in errors if code != 'unfinished']
    if any(code not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP) for code in errors):
        raise _IncompleteScan(rows)
    return rows


def robocasa_episodes(directory, run):
    attempt = Path(directory).absolute()
    try:
        try:
            key = _settled_stamp(attempt, run) if run.get("status") in {"succeeded", "cancelled", "failed"} else None
        except OSError:
            # A transient metadata read cannot authorize a cache hit.
            key = None
        except (ValueError, KeyError, TypeError, AttributeError):
            return []
        if key is None:
            return _scan(attempt, run)
        return [dict(row) for row in _EPISODES.get(key, lambda: _scan(directory, run, settled=True))]
    except _IncompleteScan as exc:
        return exc.args[0]


def robocasa_video_response(directory, run, task_id, episode_index):
    if isinstance(task_id, str) and _TASK.fullmatch(task_id) and type(episode_index) is int and 0 <= episode_index < 50:
        try:
            for _, clip in _rollouts(directory, run, task_filter=task_id, episode_filter=episode_index):
                return _PinnedVideo(clip, f"{task_id}-{episode_index}.mp4")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    raise ValueError("此回合尚无完整的原生录像")
