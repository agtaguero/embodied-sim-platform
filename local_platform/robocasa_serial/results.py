"""Bind original native stats and task/episode video files to a frozen request."""
import json
from pathlib import Path

from local_platform.native.input_identity import file_identity
from ..robocasa_execution.reference import task_result


def artifact(path, root):
    if path.resolve(strict=True) != path or not path.is_relative_to(root):
        raise ValueError("Native evidence must stay in its invocation directory")
    return {"path": str(path), **file_identity(path)}


def collect(spec, *, exit_code):
    if exit_code != 0:
        raise ValueError(f"Native evaluator failed (exit {exit_code})")
    output, config = Path(spec["cwd"]), spec["configuration"]
    path = output / "native-result.json"
    artifact(path, output)
    if path.stat().st_size > 16 * 1024**2:
        raise ValueError("Native result exceeds its bounded size")
    result = json.loads(path.read_text())
    if (result.get("schema") != "robocasa-native-sequence-result.v1"
            or result.get("invocation") != config or result.get("model_identity") != spec["model_identity"]
            or result.get("request_sha256") != spec["request_sha256"]
            or result.get("runtime_identities") != spec["native_identity"]):
        raise ValueError("Native result differs from the frozen invocation")
    expected = [task_result(output, row["task_id"], config["split"], row["episodes"]) for row in config["tasks"]]
    if result["tasks"] != expected:
        raise ValueError("Published cases differ from original native statistics or videos")
    cases, stats, initial = [], [], []
    for task in expected:
        stats.append(artifact(output / task["stats_path"], output))
        initial.append(artifact(output / task["initial_states_path"], output))
        for episode in task["episodes"]:
            cases.append({**episode, "task_id": task["task_id"], "split": task["split"],
                          "video": artifact(output / episode["video"], output)})
    successes = sum(row["success"] for row in cases)
    if result.get("completed_episodes") != len(cases) or result.get("successes") != successes:
        raise ValueError("Native task totals differ from the full requested sequence")
    artifacts = {"native_result": artifact(path, output), "task_stats": stats, "initial_states": initial}
    if spec.get("paired_policy"):
        artifacts["first_native_action"] = artifact(output / "first-native-action.json", output)
    return {"benchmark_id": "robocasa", "status": "completed", "cases": cases,
            "requested_cases": len(cases), "completed_cases": len(cases),
            "task_success": {task["task_id"]: task["successes"] / task["completed_episodes"] for task in expected},
            "metrics": {"success": successes / len(cases)}, "execution_errors": 0,
            "video_decode_verified": False, "artifacts": artifacts,
            "official_score_comparable": False}
