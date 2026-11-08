"""RecordEpisode final success must not replace PPO's success-once metric."""
import json

import h5py
import numpy as np
import pytest

from local_platform.maniskill_execution.results import collect


@pytest.fixture
def result(tmp_path):
    binding = {"task_id": "PushCube-v1", "max_episode_steps": 50,
               "robot_ids": ["panda"], "control_mode": "pd_joint_delta_pos", "action_dimension": 8, "observation_dimension": 35}
    spec = {"binding": binding, "result_directory": str(tmp_path), "requested_cases": 1,
            "num_eval_steps": 50, "catalog_sha256": "fixture"}
    metadata = {"env_info": {"env_id": "PushCube-v1", "max_episode_steps": 50,
                 "env_kwargs": {"control_mode": "pd_joint_delta_pos", "num_envs": 1,
                 "obs_mode": "state", "sim_backend": "physx_cuda", "reconfiguration_freq": 1}},
                "episodes": [{"episode_id": 0, "elapsed_steps": 50, "control_mode": "pd_joint_delta_pos",
                              "episode_seed": 1791095845, "success": False}]}
    (tmp_path / "trajectory.json").write_text(json.dumps(metadata))
    with h5py.File(tmp_path / "trajectory.h5", "w") as h:
        g = h.create_group("traj_0")
        g["actions"] = np.zeros((50, 8), dtype=np.float32)
        g["obs"] = np.zeros((51, 35), dtype=np.float32)
        g["rewards"] = np.ones(50, dtype=np.float32)
        g["success"] = np.array([True] + [False] * 49)
        g["truncated"] = np.array([False] * 49 + [True])
    (tmp_path / "0.mp4").write_bytes(b"opaque video; decode is explicitly not claimed")
    log = tmp_path / "native.log"
    log.write_text("Evaluated 50 steps resulting in 1 episodes\n"
                   "eval_success_once_mean=1.0\neval_success_at_end_mean=0.0\n"
                   "eval_return_mean=50.0\neval_reward_mean=1.0\neval_episode_len_mean=50.0\n")
    return spec, log


def test_retains_both_native_success_definitions_and_real_episode_seed(result):
    spec, log = result
    value = collect(spec, log, exit_code=0)
    assert value["metrics"]["success_once"] == 1 and value["metrics"]["success_at_end"] == 0
    assert value["cases"][0]["native_episode_seed"] == 1791095845
    assert value["cases"][0]["trajectory_key"] == "traj_0"
    assert value["completed_cases"] == 1 and value["execution_errors"] == 0
    assert not value["official_score_comparable"] and not value["video_decode_verified"]


@pytest.mark.parametrize("broken", ["exit", "traceback", "count", "metric", "partial", "actions", "obs", "metadata", "video"])
def test_incomplete_or_inconsistent_execution_is_not_a_task_failure(result, broken):
    spec, log = result
    root = log.parent
    if broken == "traceback":
        log.write_text(log.read_text() + "Traceback (most recent call last):\n")
    elif broken == "count":
        log.write_text(log.read_text().replace("1 episodes", "0 episodes"))
    elif broken == "metric":
        log.write_text(log.read_text().replace("success_once_mean=1.0", "success_once_mean=0.0"))
    elif broken in {"partial", "actions", "obs"}:
        with h5py.File(root / "trajectory.h5", "a") as h:
            if broken == "partial":
                h["traj_0/truncated"][-1] = False
            else:
                del h["traj_0"][broken]
                h["traj_0"][broken] = np.zeros((50, 7))
    elif broken == "metadata":
        path = root / "trajectory.json"
        data = json.loads(path.read_text())
        data["episodes"][0]["success"] = True
        path.write_text(json.dumps(data))
    elif broken == "video":
        (root / "0.mp4").unlink()
    with pytest.raises(ValueError):
        collect(spec, log, exit_code=1 if broken == "exit" else 0)


@pytest.mark.parametrize("mutation", [None, "missing_arm", "different_controller", "different_robot"])
def test_multi_agent_episode_requires_exact_native_controller_map(result, mutation):
    spec, log = result
    spec["binding"]["robot_ids"] = ["panda_wristcam", "panda_wristcam"]
    mode = {"panda_wristcam-0": "pd_joint_delta_pos", "panda_wristcam-1": "pd_joint_delta_pos"}
    if mutation == "missing_arm":
        del mode["panda_wristcam-1"]
    elif mutation == "different_controller":
        mode["panda_wristcam-1"] = "pd_ee_delta_pose"
    elif mutation == "different_robot":
        mode["panda-1"] = mode.pop("panda_wristcam-1")
    path = log.parent / "trajectory.json"
    metadata = json.loads(path.read_text())
    metadata["episodes"][0]["control_mode"] = mode
    path.write_text(json.dumps(metadata))
    if mutation:
        with pytest.raises(ValueError, match="episode identity"):
            collect(spec, log, exit_code=0)
    else:
        assert collect(spec, log, exit_code=0)["completed_cases"] == 1
