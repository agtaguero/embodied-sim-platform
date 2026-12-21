"""Optional contract replay against the installed, checksum-locked evaluator.

Simulator dependencies are replaced only for this test. The complete upstream
Python module is imported unchanged. Passing is control-flow evidence, not a
real environment or checkpoint evaluation.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from local_platform.robotwin_execution.reference import PolicyClient, admitted_trials, load_evaluator

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def evaluator(monkeypatch):
    configured = os.environ.get("SIM_PLATFORM_ROBOTWIN_SOURCE")
    fixtures = os.environ.get("SIM_PLATFORM_TEST_EVALUATOR_ROOT")
    source = Path(configured) if configured else ROOT / ".runtimes/sources/robotwin-source"
    if fixtures:
        source = Path(fixtures) / "robotwin-source"
    path = source / "scripts/eval_policy_xpolicylab.py"
    if configured or fixtures:
        assert path.is_file(), "Explicit locked RoboTwin source is missing"
    if not path.is_file():
        pytest.skip("Locked upstream RoboTwin checkout is not installed")
    protocol = json.loads((ROOT / "config/evaluation-protocols/robotwin-easy-hard.v2.json").read_text())
    frozen = next(row for row in protocol["sources"][0]["files"]
                  if row["path"] == "scripts/eval_policy_xpolicylab.py")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == frozen["sha256"]
    # The replay supplies args directly; YAML loading is not exercised here.
    for name in ("envs", "envs.utils", "envs.utils.create_actor", "generate_episode_instructions", "yaml"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["envs"].CONFIGS_PATH = str(source / "env_cfg/task_config") + "/"
    sys.modules["envs.utils.create_actor"].UnStableError = type("Unstable", (Exception,), {})
    sys.modules["generate_episode_instructions"].generate_episode_descriptions = (
        lambda task, info, count, seed: [{"seen": [f"{task}:{count}:{seed}"]}])
    monkeypatch.setattr(sys, "path", list(sys.path))
    return load_evaluator(source)


class Environment:
    def __init__(self, *, rejected=(), observe_error=False, action_error_at=None):
        self.events = []
        self.rejected = rejected
        self.observe_error = observe_error
        self.action_error_at = action_error_at
        self.eval_video_path = None
        self.render_freq = 0

    def setup_demo(self, *, now_ep_num, seed, **_):
        self.seed, self.take_action_cnt, self.eval_success = seed, 0, False
        self.step_lim, self.plan_success = 3, True
        self.events.append(("setup", seed, now_ep_num))

    def play_once(self):
        self.events.append(("expert", self.seed))
        return {"info": {}}

    def close_env(self, clear_cache=False):
        self.events.append(("close", self.seed, clear_cache))

    def check_success(self):
        assert self.events[-1][0] == "close", "Expert validity is checked after native close"
        self.events.append(("check", self.seed))
        return self.seed not in self.rejected

    def set_instruction(self, *, instruction):
        self.instruction = instruction

    def get_instruction(self):
        return self.instruction

    def get_obs(self):
        self.events.append(("observe", self.seed, self.take_action_cnt))
        if self.observe_error:
            raise RuntimeError("renderer failed")
        return {"joint_action": {"left_arm": np.zeros(6), "right_arm": np.zeros(6),
                                 "left_gripper": .1, "right_gripper": .9},
                "observation": {name: {"rgb": np.full((2, 3, 3), self.take_action_cnt, np.uint8)}
                                for name in ("head_camera", "left_camera", "right_camera")}}

    def take_action(self, action, *, action_type):
        assert action_type == "qpos" and action.shape == (14,)
        self.events.append(("action", self.seed, self.take_action_cnt))
        if self.take_action_cnt == self.action_error_at:
            raise RuntimeError("native action failed")
        self.take_action_cnt += 1
        self.eval_success = self.take_action_cnt == 2


def run(evaluator, env, episodes=1, *, reset=None):
    policy = SimpleNamespace(prepare_case=lambda **_: None, reset=reset or (lambda: None),
                             predict_chunk=lambda _: np.zeros((50, 14), np.float32))
    client = PolicyClient(policy, env)
    args = {"task_name": "stack_blocks_two", "policy_name": "pi05", "clear_cache_freq": 5,
            "render_freq": 0, "task_config": "demo_clean", "ckpt_setting": "official"}
    result = evaluator.eval_remote_policy("stack_blocks_two", env, args, client, 100000,
                                          usr_args={}, test_num=episodes, instruction_type="seen")
    return result, client


def test_native_rejection_close_order_chunk_observations_and_counters(evaluator):
    env = Environment(rejected={100000})
    result, client = run(evaluator, env, episodes=2)
    assert result == (100003, 2) and env.test_num == 2
    assert [row for row in env.events if row[0] == "setup"] == [
        ("setup", 100000, 0), ("setup", 100001, 0), ("setup", 100001, 0),
        ("setup", 100002, 1), ("setup", 100002, 1)]
    assert [row for row in env.events if row[0] == "observe"] == [
        ("observe", 100001, 0), ("observe", 100001, 1),
        ("observe", 100002, 0), ("observe", 100002, 1)]
    assert [row["seed"] for row in client.trials] == [100001, 100002]
    assert client.forward_count == 2
    assert len(admitted_trials(client.trials, env.test_num, env.suc)) == 2
    assert env.instruction == "stack_blocks_two:2:100002"


def test_native_five_zero_action_errors_abort_without_scoring(evaluator):
    env = Environment(observe_error=True)
    with pytest.raises(RuntimeError, match="5 consecutive env errors"):
        run(evaluator, env)
    assert env.test_num == 0 and env.suc == 0
    assert [row for row in env.events if row[0] == "close" and row[2]] == [
        ("close", seed, True) for seed in range(100000, 100005)]


def test_native_error_after_returned_action_consumes_failure(evaluator):
    env = Environment(action_error_at=1)
    result, client = run(evaluator, env)
    assert result == (100001, 0) and env.test_num == 1
    assert len(client.trials) == 1
    assert client.trials[0] == {"task_name": "stack_blocks_two", "seed": 100000, "success": False,
                                "episode_index": 0, "native_action_counter": 1,
                                "native_step_limit": 3, "instruction": "stack_blocks_two:1:100000"}


def test_native_episode_index_distinguishes_excluded_and_counted_trials(evaluator):
    class OneRendererFailure(Environment):
        def get_obs(self):
            if self.seed == 100000:
                raise RuntimeError("first candidate renderer error")
            return super().get_obs()

    env = OneRendererFailure()
    result, client = run(evaluator, env, episodes=2)
    assert result == (100003, 2)
    assert [row["episode_index"] for row in client.trials] == [0, 0, 1]
    selected = admitted_trials(client.trials, env.test_num, env.suc)
    assert [row["seed"] for row in selected] == [100001, 100002]
    assert [row["native_action_counter"] for row in selected] == [2, 2]


def test_native_reset_error_is_not_a_task_failure(evaluator):
    def fail():
        raise RuntimeError("reset disconnected")

    env = Environment()
    with pytest.raises(RuntimeError, match="reset disconnected"):
        run(evaluator, env, reset=fail)
    assert env.test_num == 0 and not any(row[0] == "action" for row in env.events)
