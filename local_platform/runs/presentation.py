"""Read-only views of saved protocol case evidence for the run detail page."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from urllib.parse import quote

from local_platform.evaluation.limits import MAX_ACTION_TRACE_BYTES
from local_platform.runs.live_episodes import live_progress
from local_platform.runs.manager import NATIVE_SOURCES
from local_platform.runs.media_api import artifact_path
from local_platform.runs.robocasa_evidence import robocasa_episodes

MAX_POINTS = 200


def _pose(observation):
    if not isinstance(observation, dict) or not isinstance(observation.get("state"), dict):
        raise ValueError("轨迹缺少原生末端位姿观测")
    arm = observation["state"].get("arm")
    if (not isinstance(arm, dict) or arm.get("kind") != "ee_pose"
            or arm.get("units") != "m,xyzw" or arm.get("frame") != "world"):
        raise ValueError("轨迹末端位姿的类型、单位或参考系无效")
    values = arm.get("values")
    if (not isinstance(values, list) or len(values) != 7
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in values)):
        raise ValueError("轨迹末端位姿必须包含 7 个有限数值")
    return list(values)


def _json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("轨迹 JSON 含重复字段")
        value[key] = item
    return value


def _nonfinite(_value):
    raise ValueError("轨迹包含非有限数值")


def _trajectory(run, episode, runs_directory):
    trace = episode.get("trace")
    if not isinstance(trace, dict):
        raise ValueError("此回合未保存可校验的动作轨迹")
    size, rows, sha = trace.get("size_bytes"), trace.get("rows"), trace.get("sha256")
    if (type(size) is not int or not 0 <= size <= MAX_ACTION_TRACE_BYTES
            or type(rows) is not int or rows < 0 or type(episode.get("steps")) is not int
            or rows != episode["steps"]
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)):
        raise ValueError("轨迹大小、行数或摘要记录无效")
    if (not isinstance(episode.get("case_id"), str) or not episode["case_id"]
            or episode["case_id"] != run.get("protocol_case_id")):
        raise ValueError("轨迹回合与运行案例身份不一致")
    identifier = run.get("id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{16}", identifier):
        raise ValueError("运行产物标识无效")
    root = Path(runs_directory)
    directory = root / identifier
    if root.is_symlink() or directory.is_symlink() or directory.resolve().parent != root.resolve():
        raise ValueError("运行产物目录无效")
    name = trace.get("path")
    if not isinstance(name, str) or not name or Path(name).name != name:
        raise ValueError("轨迹产物路径无效")
    path = artifact_path(directory, name)
    # Every row is checked, including rows omitted from the display sample.
    samples = set(range(rows + 1)) if rows < MAX_POINTS else {
        index * rows // (MAX_POINTS - 1) for index in range(MAX_POINTS)}
    points, count, actual_size, digest = [], 0, 0, hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise ValueError("轨迹文件类型或大小与保存记录不一致")
        while raw := stream.readline(size - actual_size + 1):
            actual_size += len(raw)
            if actual_size > size or not raw.endswith(b"\n"):
                raise ValueError("轨迹文件超过保存的大小或行不完整")
            digest.update(raw)
            row = json.loads(raw, object_pairs_hook=_json_object, parse_constant=_nonfinite)
            count += 1
            if (not isinstance(row, dict) or type(row.get("step")) is not int or row["step"] != count
                    or count > rows or row.get("case_id") != episode.get("case_id")):
                raise ValueError("轨迹案例身份或控制步顺序不一致")
            values = _pose(row.get("observation_summary"))
            if count - 1 in samples:
                points.append({"step": count - 1, "values": values})
    if actual_size != size or count != rows or digest.hexdigest() != sha:
        raise ValueError("轨迹 SHA256、字节数或行数与保存记录不一致")
    points.append({"step": rows, "values": _pose(episode.get("final_observation"))})
    return points


def native_attempt_path(run):
    source = run.get("source_kind")
    if source not in NATIVE_SOURCES:
        return None
    namespace = source.removesuffix("_native")
    execution = run.get(f"{namespace}_execution_id")
    stream = run.get(f"{namespace}_stream_id")
    if not execution or not stream:
        return None
    base = namespace.replace("_", "-")
    return (f"/{base}-executions/{quote(execution, safe='')}/streams/"
            f"{quote(stream, safe='')}/attempts/{quote(run['id'], safe='')}")


def present_native_run(run, runs_directory, *, detail=False, domain_files=None):
    """Project native evidence into run history without modifying the frozen result."""
    attempt = native_attempt_path(run)
    if not attempt:
        return run
    result = run.get("result") or {}
    published = result.get("cases") or []
    count = len(published)
    retained = []
    if not published and run["source_kind"] == "robocasa_serial_native" and run["status"] != "queued":
        retained = robocasa_episodes(runs_directory / run["id"], run)
        count = len(retained)
    view = {**run, "completed_episodes": count, "native_attempt_path": attempt}
    if not published and run["source_kind"] != "robocasa_serial_native" and run["status"] != "queued":
        view.update(live_progress(runs_directory, run, detail=detail, domain_files=domain_files))
    if detail and retained:
        view["native_episodes"] = [{
            "episode_index": row["episode_index"], "task_id": row["task_id"], "success": row["success"],
            "video_url": (f"/api/runs/{run['id']}/robocasa-videos/{quote(row['task_id'], safe='')}/"
                          f"{row['episode_index']}") if row["video"] else None,
        } for row in retained]
    return view


def present_run(run, runs_directory, *, domain_files=None):
    """Add display fields to a response copy, leaving stored result identity intact."""
    if run.get("source_kind") in NATIVE_SOURCES:
        return present_native_run(run, runs_directory, detail=True, domain_files=domain_files)
    result = run.get("result")
    if (run.get("source_kind") != "protocol_cases" or run.get("protocol_task_controller")
            or not isinstance(result, dict)):
        return run
    episodes = result.get("episodes")
    presentation = {**result, "trajectory": []}
    try:
        if not isinstance(episodes, list) or any(not isinstance(episode, dict) for episode in episodes):
            raise ValueError("运行缺少有效的回合记录")
        displayed = []
        for episode in episodes:
            item = dict(episode)
            index = item.get("episode_index")
            if "episode" not in item and type(index) is int and index >= 0:
                item["episode"] = index + 1
            displayed.append(item)
        presentation["episodes"] = displayed
        if len(episodes) != 1:
            raise ValueError("单案例运行缺少唯一回合的轨迹记录")
        presentation["trajectory"] = _trajectory(run, episodes[0], runs_directory)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        presentation["trajectory_error"] = "观测轨迹不可用：" + str(exc)
    return {**run, "result": presentation}
