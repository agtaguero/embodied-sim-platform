"""Associate original Simpler outcomes with their native video and action plot."""
import hashlib
import json
import math
from pathlib import Path
import re

from .native import SOURCE_REVISION, invocation


def artifact(path, root):
    if path.resolve(strict=True) != path or not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Native evidence must be a regular local file: {path}")
    sha = hashlib.sha256()
    with path.open("rb") as reader:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            sha.update(block)
    return {"path": str(path), "sha256": sha.hexdigest(), "size_bytes": path.stat().st_size}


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
    return {"status": "completed", "cases": cases, "metrics": {"success": average},
            "requested_cases": config["episodes"], "completed_cases": len(cases),
            "execution_errors": 0, "artifacts": {"native_result": result_artifact},
            "video_decode_verified": False, "official_score_comparable": False}
