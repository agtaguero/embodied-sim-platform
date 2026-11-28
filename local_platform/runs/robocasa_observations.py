"""Read bounded, attempt-owned snapshots from the native RoboCasa sampler."""
import base64
import io
import math
import os

from PIL import Image

from .robocasa_evidence import _directories, _native, _read_record, _request


_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError,
           Image.DecompressionBombError)
_REASONS = {
    "available": None,
    "waiting": "此回合尚无观测样本，运行中会继续刷新。",
    "unrecorded": "本次运行没有保存此回合的逐步观测。",
    "invalid": "观测记录无法通过运行归属或内容校验。",
    "out_of_range": "所选回合超出本次运行的任务范围。",
}


def _episode(tasks, index):
    if type(index) is not int or index < 0:
        raise ValueError("Invalid sequence index")
    for task in tasks:
        if index < task["episodes"]:
            return task, index
        index -= task["episodes"]
    raise ValueError("Unknown episode")


def _step_limit(task, run):
    limit = task.get("max_steps", run.get("max_steps"))
    if type(limit) is not int or not 0 < limit <= 100_000:
        raise ValueError("Invalid step limit")
    return limit


def _preview(observations, tasks, run):
    record = _read_record(observations, "latest.json", 256 * 1024)
    step, index = record["step"], record["episode_index"]
    if (record["schema"] != "robocasa-observation-preview.v1" or
            record["camera"] != "video.robot0_agentview_left" or type(index) is not int or type(step) is not int):
        raise ValueError("Invalid native preview")
    sequence_index = 0
    for task in tasks:
        if record["task_id"] == task["task_id"]:
            if not 0 <= index < task["episodes"] or not 0 <= step <= _step_limit(task, run):
                raise ValueError("Preview outside native episode")
            sequence_index += index
            break
        sequence_index += task["episodes"]
    else:
        raise ValueError("Preview task outside native request")
    raw = base64.b64decode(record["jpeg_base64"], validate=True)
    if not raw.endswith(b"\xff\xd9"):
        raise ValueError("Incomplete preview image")
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != "JPEG" or image.size != (256, 256) or image.mode != "RGB":
            raise ValueError("Unexpected preview image format")
        image.load()
    return {"task_id": task["task_id"], "episode_index": index, "sequence_index": sequence_index,
            "step": step, "camera": record["camera"]}, record["jpeg_base64"]


def _points(observations, task, index, run):
    with _directories((task["task_id"],), observations) as folder:
        record = _read_record(folder, f"episode-{index:04d}.json", 64 * 1024)
    points = record["points"]
    if (record["schema"] != "robocasa-observation-trajectory.v1" or record["task_id"] != task["task_id"] or
            type(record["episode_index"]) is not int or record["episode_index"] != index or
            record["source"] != "state.end_effector_position_relative" or record["frame"] != "robot_base" or
            record["units"] != "m" or not isinstance(points, list) or not 1 <= len(points) <= 200):
        raise ValueError("Invalid native trajectory")
    limit, previous = _step_limit(task, run), -1
    cleaned = []
    for point in points:
        step, values = point["step"], point["values"]
        if (type(step) is not int or not previous < step <= limit or
                not isinstance(values, list) or len(values) != 3 or
                any(type(v) not in (float, int) or not math.isfinite(v) for v in values)):
            raise ValueError("Invalid native trajectory point")
        cleaned.append({"step": step, "values": values})
        previous = step
    first = record.get("first_success_step")
    if first is not None and (type(first) is not int or first < 1
                              or first <= limit and not any(p["step"] == first for p in cleaned)):
        raise ValueError("Invalid first success step")
    return {**{key: record[key] for key in ("source", "frame", "units")}, "points": cleaned,
            "first_success_step": first}


def _latest_trajectory(tasks, folder):
    offset = sum(task["episodes"] for task in tasks)
    for task in reversed(tasks):
        offset -= task["episodes"]
        try:
            with _directories((task["task_id"],), folder) as task_dir:
                names = set(os.listdir(task_dir))
        except FileNotFoundError:
            continue
        for index in reversed(range(task["episodes"])):
            if f"episode-{index:04d}.json" in names:
                return offset + index
    return None


def _collect(native, run, sequence_index, result, include_preview):
    spec = _request(native, run)
    tasks = spec["configuration"]["tasks"]
    if sequence_index is not None:
        task, index = _episode(tasks, sequence_index)
        result.update(task_id=task["task_id"], episode_index=index)
    if (spec.get("native_identity") or {}).get("observation_schema") != "robocasa-live-observations.v1":
        return "unrecorded"
    with _directories(("observations",), native) as folder:
        try:
            preview, encoded = _preview(folder, tasks, run)
        except FileNotFoundError:
            preview = None
        except _ERRORS:
            result["preview_status"] = "invalid"
            preview = None
        if preview:
            result.update(preview=preview, preview_status="available",
                          preview_url="data:image/jpeg;base64," + encoded if include_preview else None)
        if sequence_index is None:
            sequence_index = _latest_trajectory(tasks, folder)
            if sequence_index is None:
                sequence_index = preview["sequence_index"] if preview else 0
            task, index = _episode(tasks, sequence_index)
            result.update(sequence_index=sequence_index, task_id=task["task_id"], episode_index=index)
        try:
            result.update(_points(folder, task, index, run))
        except FileNotFoundError:
            if preview and sequence_index < preview["sequence_index"]:
                return "unrecorded"
            raise
    return "available"


def observations(directory, run, sequence_index=None, *, include_preview=False):
    missing = "waiting" if run["status"] in {"queued", "running"} else "unrecorded"
    result = {"run_id": run["id"], "sequence_index": sequence_index, "task_id": None, "episode_index": None,
              "points": [], "source": None, "frame": None, "units": None,
              "preview_url": None, "preview": None, "preview_status": missing}
    if sequence_index is not None and not 0 <= sequence_index < run["episodes"]:
        status = "out_of_range"
    else:
        try:
            with _native(directory, run) as native:
                status = _collect(native, run, sequence_index, result, include_preview)
                if status == "unrecorded" and (not result["preview"] and result["preview_status"] != "invalid"):
                    result["preview_status"] = status
        except FileNotFoundError:
            status = missing
        except _ERRORS:
            status = "invalid"
    return {**result, "available": status == "available", "status": status, "reason": _REASONS[status]}
