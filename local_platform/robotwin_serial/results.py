"""Associate counted upstream episode indexes with their exact native videos."""
import json
from pathlib import Path

from local_platform.native.input_identity import file_identity
from ..robotwin_execution.reference import admitted_trials


def artifact(path, root):
    if path.resolve(strict=True) != path or not path.is_relative_to(root):
        raise ValueError("Native evidence must stay in its invocation directory")
    return {"path": str(path), **file_identity(path)}


def collect(spec, *, exit_code):
    if exit_code != 0:
        raise ValueError(f"Native evaluator failed (exit {exit_code})")
    output, config = Path(spec["cwd"]), spec["configuration"]
    path = output / "native-result.json"
    if path.resolve(strict=True) != path:
        raise ValueError("Native result must be a canonical local file")
    if path.stat().st_size > 4 * 1024**2:
        raise ValueError("Native result exceeds its bounded size")
    result = json.loads(path.read_text())
    if (result.get("schema") != "robotwin-serial-native-result.v1"
            or result.get("invocation") != config or result.get("model_identity") != spec["model_identity"]
            or result.get("request_sha256") != spec["request_sha256"]
            or result.get("runtime_identity") != spec["native_identity"]
            or result.get("callback_errors") != [] or result.get("completed_episodes") != config["episodes"]
            or result.get("requested_episodes") != config["episodes"]):
        raise ValueError("Native result differs from the frozen invocation")
    episodes = admitted_trials(result["trials"], result["completed_episodes"], result["successes"])
    if episodes != result["episodes"] or result["excluded_rollouts"] != len(result["trials"]) - len(episodes):
        raise ValueError("Native admitted episodes differ from the callback record")
    expected_videos = {f"episode{index}.mp4" for index in range(config["episodes"])}
    if {p.name for p in output.glob("*.mp4")} != expected_videos:
        raise ValueError("Native videos do not cover the exact admitted episode indexes")
    cases = []
    previous_seed = 100000 * (1 + config["eval_seed"]) - 1
    for episode in episodes:
        if episode["task_name"] != config["task"] or episode["seed"] <= previous_seed:
            raise ValueError("Native admitted seed sequence or task differs")
        if episode["native_step_limit"] != spec["max_steps"]:
            raise ValueError("Native task horizon differs from the fixed plan")
        previous_seed = episode["seed"]
        video = artifact(output / f"episode{episode['episode_index']}.mp4", output)
        if video["size_bytes"] == 0:
            raise ValueError("Native episode video is empty")
        cases.append({**episode, "video": video})
    if result["next_seed"] != previous_seed + 1:
        raise ValueError("Native final candidate cursor differs from the admitted sequence")
    return {"benchmark_id": "robotwin", "status": "completed", "cases": cases,
            "requested_cases": config["episodes"], "completed_cases": len(cases),
            "metrics": {"success": result["successes"] / len(cases)}, "execution_errors": 0,
            "excluded_rollouts": result["excluded_rollouts"], "video_decode_verified": False,
            "artifacts": {"native_result": artifact(path, output)}, "official_score_comparable": False}
