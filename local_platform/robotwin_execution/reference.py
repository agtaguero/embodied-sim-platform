"""Run the locked serial evaluator through its policy-client interface.

This boundary does not implement a simulator loop or select candidate seeds.
The caller must run it in a dedicated RoboTwin process and own its lifetime.
The serial service and the independent reference command share this boundary.
"""
from __future__ import annotations

from contextlib import contextmanager
import importlib.util
import os
from pathlib import Path

from local_platform.native.live_progress import progress_message
from . import io
from .assets import AssetSnapshot


def policy_observation(value):
    """Translate the native XPolicyLab schema without image or state fallback."""
    if (value.get("data_format_version") != "v1.0" or value.get("env_idx") != 0
            or value.get("additional_info", {}).get("frequency") != 30):
        raise ValueError("Expected the serial RoboTwin v1.0 observation at frequency 30")
    state, vision = value["state"], value["vision"]
    joints = {}
    for side in ("left", "right"):
        joints[f"{side}_arm"] = io.vector(state[f"{side}_arm_joint_state"], 6, f"{side} arm")
        joints[f"{side}_gripper"] = io.vector(state[f"{side}_ee_joint_state"], 1, f"{side} gripper")[0]
    cameras = {"head_camera": "cam_head", "left_camera": "cam_left_wrist",
               "right_camera": "cam_right_wrist"}
    native = {"joint_action": joints, "observation": {
        name: {"rgb": vision[key]["color"]} for name, key in cameras.items()
    }}
    return io.observation(native, value["instruction"])


class PolicyClient:
    """Expose the upstream call API over the existing independent policy process."""

    _robotwin_protocol = "ws"

    def __init__(self, policy, environment=None, asset_guard=None, on_forward=None, on_episode=None):
        from local_platform.native.evaluation_warmup import NativeActionGate
        self.gate = NativeActionGate.from_environment()
        self.pending_action = None
        self.on_forward = on_forward
        self.on_episode = on_episode
        self.reported = 0
        self.asset_guard = asset_guard
        self.policy = policy
        self.environment = environment
        self.observation = None
        self.trials = []
        self.callback_errors = []
        self.forward_count = 0

    def report_admitted(self):
        # trial_end precedes the upstream zero-action exclusion. Only its counter
        # advancing at the next prepare (or return) commits the preceding trial.
        if self.on_episode and self.trials and self.reported < self.environment.test_num:
            trial = self.trials[-1]
            if trial["episode_index"] == self.reported == self.environment.test_num - 1:
                self.reported += 1
                try:
                    self.on_episode(trial)
                except Exception as error:
                    progress_message(f"Live episode reporting unavailable: {error}")

    def call(self, *, func_name, obs=None):
        if func_name == "prepare_case":
            try:
                if self.asset_guard is not None:
                    self.asset_guard.check()
                self.policy.prepare_case(**obs)
            except Exception as error:
                # Upstream intentionally ignores prepare/trial callbacks. Keep
                # their failure visible to the caller's validation result.
                self.callback_errors.append(f"prepare_case: {type(error).__name__}: {error}")
                raise
            self.report_admitted()
        elif func_name == "reset":
            self.observation = None
            return self.policy.reset()
        elif func_name == "update_obs":
            self.observation = policy_observation(obs)
        elif func_name == "get_action":
            if self.observation is None:
                raise ValueError("Native update_obs is required before get_action")
            if self.gate and not self.gate.activated:
                self.policy.wait_until_ready()
                self.gate.before_inference()
            actions = io.action_chunk(self.policy.predict_chunk(self.observation), max_actions=50)
            if self.gate and not self.gate.recorded:
                self.pending_action = actions[0].copy()
            self.forward_count += 1
            if self.on_forward:
                self.on_forward(self.observation, actions, self.policy.last_forward)
            # The original evaluator consumes the returned rows. No action
            # clipping, chunk slicing, padding, gripper or coordinate mapping.
            return actions
        elif func_name == "trial_end":
            try:
                if self.asset_guard is not None:
                    self.asset_guard.check()
                trial = dict(obs)
                if self.environment is not None:
                    trial.update(episode_index=self.environment.test_num,
                                 native_action_counter=self.environment.take_action_cnt,
                                 native_step_limit=self.environment.step_lim,
                                 instruction=self.environment.get_instruction())
                self.trials.append(trial)
            except Exception as error:
                self.callback_errors.append(f"trial_end: {type(error).__name__}: {error}")
                raise
        else:
            raise NotImplementedError(f"Unsupported native policy operation: {func_name}")


def admitted_trials(trials, completed, successes):
    """Read native episode indexes; do not independently classify exceptions.

    Upstream notifies trial_end before excluding a zero-returned-action error.
    The next attempt then reports the same native episode index and overwrites
    its native video. Only the last trial at each completed index is admitted.
    """
    episodes = {}
    for trial in trials:
        index = trial["episode_index"]
        if type(index) is not int or not 0 <= index < completed:
            raise ValueError("Native trial index lies outside completed episodes")
        if type(trial["success"]) is not bool:
            raise ValueError("Native trial success must be boolean")
        episodes[index] = trial
    if set(episodes) != set(range(completed)):
        raise ValueError("Native callbacks do not cover every completed episode")
    selected = [episodes[index] for index in range(completed)]
    if sum(row["success"] for row in selected) != successes:
        raise ValueError("Native trial outcomes differ from the evaluator aggregate")
    return selected


@contextmanager
def source_directory(source):
    previous = Path.cwd()
    os.chdir(source)
    try:
        yield
    finally:
        os.chdir(previous)


def load_evaluator(source):
    """Import the complete verified upstream module, without rewriting code."""
    path = source / "scripts/eval_policy_xpolicylab.py"
    spec = importlib.util.spec_from_file_location("_robotwin_serial_reference", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def evaluate(source_path, task_id, difficulty, policy, output, *, episodes=100, eval_seed=0,
             expected_identity=None, on_forward=None, on_episode=None):
    """Delegate configuration, admission, rollout and statistics to upstream.

    A reduced episodes value is the native test_num option, including its
    instruction-generation effect; it is not a prefix of a 100-trial run.
    """
    if type(episodes) is not int or not 1 <= episodes <= 100:
        raise ValueError("Native test_num must be an integer in [1,100]")
    if type(eval_seed) is not int or eval_seed < 0:
        raise ValueError("Native evaluation seed must be a nonnegative integer")
    output = Path(output).resolve(strict=True)
    from .native import inspect_runtime
    from ..runners import robotwin

    options = {"protocol_id": expected_identity["protocol_id"]} if expected_identity is not None else {}
    assets = AssetSnapshot(source_path, difficulty)
    source, _, identity, _ = inspect_runtime(
        source_path, task_id, difficulty, asset_snapshot=assets, **options)
    assets.check()
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("Native runtime changed since the invocation was frozen")
    with source_directory(source):
        robotwin._activate(source)
        evaluator = load_evaluator(source)
        options = {"task_name": task_id, "task_config": identity["native_task_config"],
                   "policy_name": "pi05", "ckpt_setting": "official-step-29999",
                   "expert_check": True, "frequency": 30, "action_type": "joint"}
        args, embodiment = evaluator.load_task_args(options)
        if embodiment != "aloha-agilex":
            raise ValueError("The policy binding requires Aloha-AgileX")
        instruction_type = evaluator.resolve_eval_instruction(options, args)
        args["eval_video_save_dir"] = output
        camera = evaluator.get_camera_config(args["camera"]["head_camera_type"])
        video_size = f"{camera['w']}x{camera['h']}"
        env = evaluator.class_decorator(task_id)
        client = PolicyClient(policy, env, assets, on_forward, on_episode)
        if client.gate:
            native_take_action = env.take_action
            def observe_action(action, *args, **kwargs):
                returned = native_take_action(action, *args, **kwargs)
                if client.pending_action is not None:
                    import numpy as np
                    actual = np.asarray(action).reshape(-1)
                    if not np.array_equal(actual, client.pending_action):
                        raise ValueError("RoboTwin applied a different first policy action")
                    client.gate.after_step(actual)
                    client.pending_action = None
                return returned
            env.take_action = observe_action
        try:
            next_seed, successes = evaluator.eval_remote_policy(
                task_id, env, args, client, 100000 * (1 + eval_seed),
                usr_args=options, test_num=episodes, video_size=video_size,
                instruction_type=instruction_type,
            )
            client.report_admitted()
            result = {"next_seed": next_seed, "successes": successes,
                      "completed_episodes": env.test_num, "requested_episodes": episodes,
                      "trials": client.trials, "policy_forwards": client.forward_count,
                      "callback_errors": client.callback_errors,
                      "runtime_identity": identity, "configuration": args,
                      "evaluator": "scripts/eval_policy_xpolicylab.py:eval_remote_policy",
                      "scope": "native_reference_validation_not_platform_full_acceptance"}
        finally:
            # Upstream normally closes each trial; exceptional prepare/reset
            # exits can leave an environment alive. Release only after its
            # evaluator has returned or raised, never between its operations.
            env.close_env(clear_cache=True)
        assets.check()
        if client.callback_errors:
            raise RuntimeError("Native policy callbacks failed: " + "; ".join(client.callback_errors))
        result["episodes"] = admitted_trials(client.trials, env.test_num, successes)
        result["excluded_rollouts"] = len(client.trials) - len(result["episodes"])
        return result
