"""Policy boundary and delegation checks; these are not native GPU evidence."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.robotwin_execution import io, native, reference
from local_platform.runners import robotwin


def observation():
    return {"data_format_version": "v1.0", "env_idx": 0,
            "additional_info": {"frequency": 30}, "instruction": "stack the blocks",
            "state": {"left_arm_joint_state": np.arange(6), "left_ee_joint_state": [.25],
                      "right_arm_joint_state": np.arange(6) + 10, "right_ee_joint_state": [.75]},
            "vision": {key: {"color": np.full((4, 6, 3), fill, np.uint8)}
                       for key, fill in (("cam_head", 11), ("cam_left_wrist", 22),
                                         ("cam_right_wrist", 33))}}


def test_observation_preserves_all_cameras_order_and_native_values():
    source = observation()
    result = reference.policy_observation(source)
    np.testing.assert_array_equal(result["state"], [0, 1, 2, 3, 4, 5, .25, 10, 11, 12, 13, 14, 15, .75])
    assert result["state"].dtype == np.float32
    for name, fill in (("cam_high", 11), ("cam_left_wrist", 22), ("cam_right_wrist", 33)):
        assert np.all(result["images"][name] == fill)
    source["vision"]["cam_head"]["color"][:] = 0
    assert np.all(result["images"]["cam_high"] == 11)
    assert io.model_input(result)["images"]["cam_high"].shape == (3, 4, 6)


@pytest.mark.parametrize("missing", ["cam_head", "cam_left_wrist", "cam_right_wrist"])
def test_no_camera_substitution(missing):
    value = observation()
    del value["vision"][missing]
    with pytest.raises(KeyError):
        reference.policy_observation(value)


@pytest.mark.parametrize("field", ["left_arm_joint_state", "right_arm_joint_state",
                                  "left_ee_joint_state", "right_ee_joint_state"])
def test_no_state_substitution(field):
    value = observation()
    del value["state"][field]
    with pytest.raises(KeyError):
        reference.policy_observation(value)


def test_client_updates_between_actions_and_reset_clears_observation():
    inputs, events = [], []
    actions = np.arange(50 * 14, dtype=np.float32).reshape(50, 14)
    policy = SimpleNamespace(prepare_case=lambda **kw: events.append(("prepare", kw)),
                             reset=lambda: events.append(("reset",)),
                             predict_chunk=lambda obs: inputs.append(obs) or actions)
    client = reference.PolicyClient(policy)
    client.call(func_name="prepare_case", obs={"seed": 100000})
    client.call(func_name="reset")
    with pytest.raises(ValueError, match="update_obs"):
        client.call(func_name="get_action")
    first, second = observation(), observation()
    second["state"]["left_arm_joint_state"] = np.arange(6) + 20
    client.call(func_name="update_obs", obs=first)
    client.call(func_name="update_obs", obs=second)
    np.testing.assert_array_equal(client.call(func_name="get_action"), actions)
    assert inputs[0]["state"][0] == 20
    assert client.forward_count == 1
    client.call(func_name="trial_end", obs={"seed": 100000, "success": False})
    assert client.trials == [{"seed": 100000, "success": False}]
    client.call(func_name="reset")
    assert events == [("prepare", {"seed": 100000}), ("reset",), ("reset",)]
    assert client.observation is None


def test_prepare_failure_remains_visible_if_upstream_ignores_it():
    def fail(**_):
        raise RuntimeError("policy disconnected")

    client = reference.PolicyClient(SimpleNamespace(prepare_case=fail))
    with pytest.raises(RuntimeError, match="disconnected"):
        client.call(func_name="prepare_case", obs={})
    assert client.callback_errors == ["prepare_case: RuntimeError: policy disconnected"]


@pytest.mark.parametrize("fail", [False, True])
def test_delegates_one_full_configuration_and_cleans_up(tmp_path, monkeypatch, fail):
    monkeypatch.setattr(reference, "AssetSnapshot", lambda *a: SimpleNamespace(check=lambda: None))
    events = []
    args = {"camera": {"head_camera_type": "D435"}, "clear_cache_freq": 5,
            "collect_data": True, "render_freq": 0, "eval_video_log": True}
    original = deepcopy(args)
    env = SimpleNamespace(test_num=2, close_env=lambda **kw: events.append(("close", kw)))

    def run(task, actual_env, actual_args, client, seed, **kwargs):
        assert Path.cwd() == tmp_path
        assert actual_env is env and isinstance(client, reference.PolicyClient)
        assert actual_args == {**original, "eval_video_save_dir": tmp_path}
        assert seed == 300000 and kwargs["test_num"] == 2
        assert kwargs["video_size"] == "320x240" and kwargs["instruction_type"] == "unseen"
        assert kwargs["usr_args"]["expert_check"] is True
        events.append(("native", task))
        if fail:
            raise RuntimeError("native evaluator failed")
        client.trials.extend([{"episode_index": 0, "seed": seed + 2, "success": False},
                              {"episode_index": 1, "seed": seed + 3, "success": True}])
        return seed + 4, 1

    evaluator = SimpleNamespace(load_task_args=lambda _: (args, "aloha-agilex"),
                                resolve_eval_instruction=lambda *_: "unseen",
                                get_camera_config=lambda _: {"w": 320, "h": 240},
                                class_decorator=lambda _: env, eval_remote_policy=run)
    monkeypatch.setattr(native, "inspect_runtime", lambda *_, **kw:
                        (tmp_path, {}, {"native_task_config": "demo_randomized"}, {}))
    monkeypatch.setattr(robotwin, "_activate", lambda _: None)
    monkeypatch.setattr(reference, "load_evaluator", lambda _: evaluator)
    cwd = Path.cwd()
    if fail:
        with pytest.raises(RuntimeError, match="native evaluator failed"):
            reference.evaluate(tmp_path, "stack_blocks_two", "hard", object(), tmp_path,
                               episodes=2, eval_seed=2)
    else:
        result = reference.evaluate(tmp_path, "stack_blocks_two", "hard", object(), tmp_path,
                                    episodes=2, eval_seed=2)
        assert result["successes"] == 1 and result["completed_episodes"] == 2
        assert result["next_seed"] == 300004
    assert events == [("native", "stack_blocks_two"), ("close", {"clear_cache": True})]
    assert Path.cwd() == cwd


def test_native_indexes_resolve_excluded_rollouts_without_reclassifying_errors():
    trials = [{"episode_index": 0, "seed": 100000, "success": False},
              {"episode_index": 0, "seed": 100001, "success": True},
              {"episode_index": 1, "seed": 100002, "success": False}]
    assert reference.admitted_trials(trials, 2, 1) == trials[1:]
    with pytest.raises(ValueError, match="aggregate"):
        reference.admitted_trials(trials, 2, 2)
    with pytest.raises(ValueError, match="cover"):
        reference.admitted_trials(trials[:2], 2, 1)
    with pytest.raises(ValueError, match="outside"):
        reference.admitted_trials(trials, 1, 1)


def test_trial_evidence_failure_cannot_be_silently_accepted():
    client = reference.PolicyClient(object(), SimpleNamespace())
    with pytest.raises(AttributeError):
        client.call(func_name="trial_end", obs={"seed": 100000, "success": True})
    assert client.callback_errors[0].startswith("trial_end: AttributeError:")



def test_live_episode_waits_for_upstream_admission():
    env = SimpleNamespace(test_num=0)
    emitted = []
    client = reference.PolicyClient(object(), env, on_episode=emitted.append)
    client.trials.append({"episode_index": 0, "seed": 10, "success": False})
    client.report_admitted()
    assert emitted == []
    client.trials.append({"episode_index": 0, "seed": 11, "success": True})
    env.test_num = 1
    client.report_admitted()
    client.report_admitted()
    assert emitted == [{"episode_index": 0, "seed": 11, "success": True}]


def test_progress_failure_preserves_policy_callbacks_and_the_next_report(monkeypatch):
    env = SimpleNamespace(test_num=1)
    prepared, reports = [], []
    def report(trial):
        reports.append(trial["episode_index"])
        raise TypeError("unavailable journal")
    def closed(*args, **kwargs):
        raise BrokenPipeError()
    monkeypatch.setattr("builtins.print", closed)
    client = reference.PolicyClient(SimpleNamespace(prepare_case=lambda **kw: prepared.append(kw)), env, on_episode=report)
    client.trials.append({"episode_index": 0})
    client.call(func_name="prepare_case", obs={"seed": 1})
    env.test_num = 2
    client.trials.append({"episode_index": 1})
    client.report_admitted()
    assert prepared == [{"seed": 1}] and reports == [0, 1] and not client.callback_errors
