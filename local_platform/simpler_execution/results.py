"""Associate original Simpler outcomes with their native video and action plot."""
import hashlib
import json
import math
from pathlib import Path
import re

from local_platform.evaluation_protocols import digest
from . import matching
from .native import SOURCE_REVISION, invocation


def artifact(path, root):
    if path.resolve(strict=True) != path or not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Native evidence must be a regular local file: {path}")
    sha = hashlib.sha256()
    with path.open("rb") as reader:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            sha.update(block)
    return {"path": str(path), "sha256": sha.hexdigest(), "size_bytes": path.stat().st_size}


def grid_cases(spec):
    output = Path(spec["cwd"])
    config = spec["configuration"]
    preset = config["preset"]
    grid = preset["reset_grid"]
    camera = preset["env_kwargs"]["rgb_overlay_cameras"][0]
    cases = []
    for index, path in enumerate(sorted(output.glob("episode-*.json"))):
        row = json.loads(path.read_text())
        if (row["episode_index"] != index or index >= config["episodes"]
                or type(row["success"]) is not bool or path.name != f"episode-{index:04d}.json"):
            raise ValueError("Unexpected native episode receipt")
        if row["robot_init_xy"] != [grid["robot_init_x_range"][0], grid["robot_init_y_range"][0]]:
            raise ValueError("Native robot placement differs from preset")
        if grid["obj_variation_mode"] == "episode":
            if row["native_episode_id"] != grid["obj_episode_range"][0] + index:
                raise ValueError("Native episode ID differs from preset")
        else:
            xr, yr = grid["obj_init_x_range"], grid["obj_init_y_range"]
            ix, iy = divmod(index, int(yr[2]))
            expected = [lo + (hi - lo) * i / max(1, n - 1) for (lo, hi, n), i in ((xr, ix), (yr, iy))]
            if len(row["object_xy"]) != 2 or not all(math.isclose(a, b, abs_tol=1e-10)
                    for a, b in zip(row["object_xy"], expected)):
                raise ValueError("Native object placement differs from preset")
        directory = output / "native-results" / f"episode-{index:04d}"
        videos = list(directory.rglob("*.mp4"))
        prefix = "success_obj_" if row["success"] else "failure_obj_"
        if len(videos) != 1 or not videos[0].name.startswith(prefix):
            raise ValueError("Native recording differs from episode outcome")
        video = videos[0]
        reset = {k: v for k, v in row.items() if k not in {"success", "episode_index"}}
        cases.append({**row, "native_reset_sha256": digest([preset["id"], reset]), "camera": camera,
                      "video": artifact(video, output),
                      "action_plot": artifact(video.parent / "actions" / video.with_suffix(".png").name, output)})
    return cases


def collect(spec, *, exit_code):
    if exit_code != 0:
        raise ValueError(f"Native evaluator execution failed (exit {exit_code})")
    output = Path(spec["cwd"])
    result_path = output / "native-result.json"
    result_artifact = artifact(result_path, output)
    if result_artifact["size_bytes"] > 64 * 1024:
        raise ValueError("Native result exceeds its byte budget")
    result = json.loads(result_path.read_text())
    config = spec["configuration"]
    if "preset" in config:
        argv = matching.invocation(config["preset"], config["model_id"], output / "native-results")
    else:
        argv = invocation(config["task"], config["checkpoint_id"], config["init_rng"],
                          episodes=config["episodes"], logging_dir=output / "native-results")
    if (result.get("schema") != "simpler-native-result.v1" or result.get("configuration") != config
            or result.get("source_revision") != SOURCE_REVISION or result.get("native_argv") != argv
            or result.get("policy_identity") != spec["policy_identity"] or result.get("execution_errors") != 0):
        raise ValueError("Native result identity differs from the requested invocation")
    successes = result["successes"]
    if (not isinstance(successes, list) or len(successes) != config["episodes"]
            or any(type(value) is not bool for value in successes)):
        raise ValueError("Native evaluator did not complete every requested episode")
    average = sum(successes) / len(successes)
    if not math.isclose(result["native_average_success"], average, abs_tol=1e-12):
        raise ValueError("Native mean differs from the returned episode outcomes")
    if "preset" in config:
        cases = grid_cases(spec)
        if [c["success"] for c in cases] != successes:
            raise ValueError("Native receipts disagree with completed invocation")
    else:
        cases = bridge_cases(config, successes, output)
    return {"status": "completed", "cases": cases, "metrics": {"success": average},
            "requested_cases": config["episodes"], "completed_cases": len(cases),
            "execution_errors": 0, "artifacts": {"native_result": result_artifact},
            "video_decode_verified": False, "official_score_comparable": False}


def bridge_cases(config, successes, output):
    videos = {}
    for path in (output / "native-results").rglob("*.mp4"):
        match = re.match(r"^(success|failure)_obj_episode_(\d+)(?:_|\.mp4$)", path.name)
        if match is None or int(match[2]) in videos:
            raise ValueError("Unexpected or duplicate native episode video")
        videos[int(match[2])] = (path, match[1] == "success")
    if set(videos) != set(range(config["episodes"])):
        raise ValueError("Native videos do not cover the exact requested episode IDs")
    cases = []
    for episode_id, success in enumerate(successes):
        video, named_success = videos[episode_id]
        if named_success is not success:
            raise ValueError("Native video outcome disagrees with evaluator result")
        plot = video.parent / "actions" / video.with_suffix(".png").name
        cases.append({"episode_index": episode_id, "native_episode_id": episode_id, "success": success,
                      "video": artifact(video, output), "action_plot": artifact(plot, output)})
    return cases
