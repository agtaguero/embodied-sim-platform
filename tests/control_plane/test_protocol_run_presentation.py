"""Display saved native observations without rewriting scored evidence."""
from copy import deepcopy
import hashlib
import json

import pytest

from local_platform.runs.presentation import present_run


def observation(step):
    return {"state": {"arm": {"kind": "ee_pose", "units": "m,xyzw", "frame": "world",
                               "values": [step / 1000, 0.2, 0.3, 0., 0., 0., 1.]}}}


def evidence(tmp_path, steps=3, *, run_id="a" * 16):
    case_id = "case-saved-state"
    directory = tmp_path / run_id
    directory.mkdir()
    rows = [{"case_id": case_id, "step": step, "observation_summary": observation(step - 1)}
            for step in range(1, steps + 1)]
    episode = {"case_id": case_id, "episode_index": 7, "steps": steps, "success": True,
               "reward": 1., "final_observation": observation(steps)}
    run = {"id": run_id, "source_kind": "protocol_cases", "protocol_case_id": case_id,
           "status": "succeeded", "result": {"episodes": [episode], "success": True,
                                              "provenance": {"plan_sha256": "c" * 64}}}
    path = directory / "policy-actions.jsonl"
    save_trace(run, path, rows)
    return run, path, rows


def save_trace(run, path, rows):
    raw = b"".join((json.dumps(row) + "\n").encode() for row in rows)
    path.write_bytes(raw)
    run["result"]["episodes"][0]["trace"] = {
        "path": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw), "rows": len(rows)}


@pytest.mark.parametrize("profile", ["libero-benchmark-default.v1", "libero-full130-platform-adapter.v2",
                                     "libero-reference-default.v1"])
def test_presentation_retains_original_evidence_and_final_observation(tmp_path, profile):
    run, path, _ = evidence(tmp_path)
    run["result"]["frozen_protocol"] = {"id": profile}
    before, raw = deepcopy(run), path.read_bytes()
    shown = present_run(run, tmp_path)
    assert run == before and path.read_bytes() == raw
    assert shown["result"]["episodes"][0] == {**before["result"]["episodes"][0], "episode": 8}
    assert shown["result"]["provenance"] == before["result"]["provenance"]
    assert shown["result"]["trajectory"] == [
        {"step": step, "values": observation(step)["state"]["arm"]["values"]} for step in range(4)]
    assert "trajectory_error" not in shown["result"]


def test_downsampling_keeps_endpoints_and_checks_unsampled_rows(tmp_path):
    run, path, rows = evidence(tmp_path, 600)
    shown = present_run(run, tmp_path)["result"]["trajectory"]
    assert len(shown) == 200
    assert shown[0]["step"] == 0 and shown[-1] == {"step": 600, "values": observation(600)["state"]["arm"]["values"]}
    assert 1 not in {point["step"] for point in shown}
    rows[1]["observation_summary"]["state"]["arm"]["values"][0] = float("nan")
    save_trace(run, path, rows)
    result = present_run(run, tmp_path)["result"]
    assert result["trajectory"] == [] and "非有限" in result["trajectory_error"]


@pytest.mark.parametrize("failure", ["sha", "size", "rows", "step", "case", "missing", "traversal", "absolute",
                                     "leaf_symlink", "directory_symlink", "nonfinite", "final", "shape", "units"])
def test_bad_evidence_is_explicitly_unavailable(tmp_path, failure):
    run, path, rows = evidence(tmp_path)
    episode = run["result"]["episodes"][0]
    if failure == "sha": episode["trace"]["sha256"] = "f" * 64
    elif failure == "size": episode["trace"]["size_bytes"] += 1
    elif failure == "rows": episode["trace"]["rows"] += 1
    elif failure == "missing": path.unlink()
    elif failure == "traversal": episode["trace"]["path"] = "../" + path.name
    elif failure == "absolute": episode["trace"]["path"] = str(path)
    elif failure == "leaf_symlink":
        destination = tmp_path / "external.jsonl"
        path.rename(destination)
        path.symlink_to(destination)
    elif failure == "directory_symlink":
        directory = path.parent
        destination = tmp_path / "external-directory"
        directory.rename(destination)
        directory.symlink_to(destination, target_is_directory=True)
    elif failure == "final": episode["final_observation"] = None
    else:
        if failure == "step": rows[1]["step"] = 1
        elif failure == "case": rows[1]["case_id"] = "another-case"
        elif failure == "nonfinite": rows[1]["observation_summary"]["state"]["arm"]["values"][0] = float("inf")
        elif failure == "shape": rows[1]["observation_summary"]["state"]["arm"]["values"].pop()
        elif failure == "units": rows[1]["observation_summary"]["state"]["arm"]["units"] = "mm"
        save_trace(run, path, rows)
    before = deepcopy(run)
    result = present_run(run, tmp_path)["result"]
    assert result["trajectory"] == [] and result["trajectory_error"].startswith("观测轨迹不可用：")
    assert result["episodes"][0]["episode"] == 8
    assert run == before


def test_other_run_sources_and_task_controllers_are_unchanged(tmp_path):
    run, _, _ = evidence(tmp_path)
    run["source_kind"] = "environment"
    assert present_run(run, tmp_path) is run
    run.update(source_kind="protocol_cases", protocol_task_controller=True)
    assert present_run(run, tmp_path) is run


def test_detail_route_only_adds_presentation_to_response(tmp_path):
    from local_platform.app.factory import create_app
    app = create_app(tmp_path)
    manager = app.state.manager
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    run, path, _ = evidence(runs)
    payload = json.dumps(run)
    with manager.store.db:
        manager.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], run["status"], "fixture", payload))
    raw = path.read_bytes()
    # Call the real GET handler without starting schedulers or model processes.
    route = next(route for route in app.routes if getattr(route, "path", None) == "/api/runs/{run_id}" and "GET" in route.methods)
    response = route.endpoint(run["id"])
    assert response["result"]["episodes"][0]["episode"] == 8
    assert len(response["result"]["trajectory"]) == 4
    assert manager.store.get(run["id"]) == run and path.read_bytes() == raw
    manager.store.db.close()
