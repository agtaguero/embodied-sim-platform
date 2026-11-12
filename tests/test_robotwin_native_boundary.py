"""Native boundary behavior with injected simulator, never a benchmark score."""
from copy import deepcopy
import json
from pathlib import Path
import random
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.robotwin_execution import native


def observed():
    return {"joint_action": {"left_arm": np.arange(6), "left_gripper": .1,
                             "right_arm": np.arange(6) + 6, "right_gripper": .9},
            "observation": {name: {"rgb": np.full((3, 4, 3), i, np.uint8)}
                            for i, name in enumerate(("head_camera", "left_camera", "right_camera"))}}


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    events, instances, prompts = [], [], []
    controls = SimpleNamespace(setup_error=None, expert_error=None, close_error=None,
                               observe_error=None, action_error=None, metadata_error=False,
                               plan=True, success=True, missing_camera=False, limit=800, timestep=.004)

    class Unstable(Exception):
        pass

    class Scene:
        def __init__(self):
            self.total = 0

        def step(self):
            self.total += 1

        def get_timestep(self):
            if controls.metadata_error:
                raise RuntimeError("metadata failed after normal native return")
            return controls.timestep

    class Env:
        def __init__(self):
            instances.append(self)

        def setup_demo(self, **args):
            events.append(("setup", args["seed"], args["now_ep_num"]))
            assert Path.cwd() == tmp_path
            self.scene, self.take_action_cnt, self.eval_success = Scene(), 0, False
            self.plan_success, self.step_lim = controls.plan, controls.limit
            for _ in range(2500):
                self.scene.step()
            if controls.setup_error:
                raise controls.setup_error

        def play_once(self):
            events.append(("expert",))
            if controls.expert_error:
                raise controls.expert_error
            return {"info": {"{A}": "red block"}}

        def check_success(self):
            events.append(("check_success",))
            return controls.success

        def close_env(self, clear_cache=False):
            events.append(("close", clear_cache))
            if controls.close_error:
                raise controls.close_error

        def set_instruction(self, instruction):
            self.instruction = instruction

        def get_obs(self):
            if controls.observe_error:
                raise controls.observe_error
            value = observed()
            if controls.missing_camera:
                del value["observation"]["right_camera"]
            return value

        def take_action(self, value, action_type):
            assert action_type == "qpos" and value.dtype == np.float32 and value.shape == (14,)
            self.take_action_cnt += 1
            self.scene.step()
            self.scene.step()
            if controls.action_error:
                raise controls.action_error
            self.eval_success = controls.success

    def instructions(task, episode_info, test_num, *, seed):
        prompts.append((task, deepcopy(episode_info), test_num, seed))
        return [{"seen": ["one", "two", "three"], "unseen": ["hard one", "hard two"]}]

    def load(path, task, difficulty):
        return (tmp_path, {"task_name": task}, {"step_lim": 800, "instruction_split": "seen" if difficulty == "easy" else "unseen"},
                Env, Unstable, instructions)

    monkeypatch.setattr(native, "_load", load)
    adapters = []

    def create(difficulty="easy"):
        adapter = native.NativeRoboTwin(tmp_path, "stack_blocks_two", difficulty)
        adapters.append(adapter)
        return adapter

    yield SimpleNamespace(create=create, controls=controls, events=events, instances=instances,
                          prompts=prompts, unstable=Unstable)
    controls.close_error = None
    for adapter in adapters:
        adapter.close()


def test_expert_then_same_seed_fresh_setup_keeps_native_horizon_and_settling(runtime):
    before = Path.cwd()
    adapter = runtime.create()
    expert = adapter.expert(100000, 7)
    assert expert["plan_success"] and expert["check_success"] and not expert["error"]
    value = adapter.reset(100000, 7, expert["episode_info"])
    assert len(runtime.instances) == 2
    assert [event for event in runtime.events if event[0] == "setup"] == [("setup", 100000, 7)] * 2
    assert value["step_lim"] == 800 and value["physics_steps"] == 0
    assert runtime.instances[-1].scene.native.total == 2500
    assert runtime.prompts == [("stack_blocks_two", [{"{A}": "red block"}], 100, 100000)]
    assert value["instruction"] == random.Random("100000:select").choice(["one", "two", "three"])
    assert Path.cwd() == before
    step = adapter.step(np.zeros(14))
    assert step["take_action_cnt"] == step["action_count_delta"] == adapter.returned_actions == 1
    assert step["physics_steps_delta"] == 2 and step["simulation_time"] == .008
    assert step["eval_success"] and step["terminated"] and not step["truncated"]
    with pytest.raises(RuntimeError, match="already ended"):
        adapter.step(np.zeros(14))


def test_expert_plan_failure_does_not_invoke_success_predicate_or_retry(runtime):
    adapter = runtime.create()
    runtime.controls.plan = False
    result = adapter.expert(100002, 0)
    assert not result["plan_success"] and not result["check_success"]
    assert ("check_success",) not in runtime.events
    assert len(runtime.instances) == 1 and adapter._env is None


def test_unstable_setup_and_cleanup_errors_are_explicit_and_cwd_restored(runtime):
    before = Path.cwd()
    adapter = runtime.create()
    runtime.controls.setup_error = runtime.unstable("objects unstable")
    runtime.controls.close_error = RuntimeError("close failed")
    result = adapter.expert(123, 0)
    assert result["unstable"] and "objects unstable" in result["error"]
    assert "close failed" in result["cleanup_error"] and Path.cwd() == before
    with pytest.raises(native.NativeBoundaryError) as error:
        adapter.reset(123, 0, {"info": {}})
    assert error.value.seed == 123 and error.value.unstable and error.value.stage == "setup"
    assert "close failed" in error.value.cleanup_error and adapter._env is None


def test_three_camera_failure_stays_on_exact_seed(runtime):
    adapter = runtime.create()
    runtime.controls.missing_camera = True
    value = adapter.reset(400001, 3, {"info": {}})
    assert "observation" not in value
    with pytest.raises(native.NativeBoundaryError) as error:
        adapter.observation()
    assert error.value.stage == "observation" and error.value.seed == 400001
    assert adapter.returned_actions == 0 and len(runtime.instances) == 1
    assert adapter._env is not None


def test_instruction_fallback_and_hard_split_are_recorded(runtime):
    adapter = runtime.create("hard")
    value = adapter.reset(12, 0, {"info": {}})
    assert value["instruction_split"] == "unseen" and value["instruction"].startswith("hard")
    adapter._instructions = lambda *_a, **_k: []
    value = adapter.reset(12, 0, {"info": {}})
    assert value["instruction"] == "stack_blocks_two"
    assert "IndexError" in value["instruction_fallback_reason"]


def test_returned_actions_distinguishes_native_raise_from_later_observation_failure(runtime):
    adapter = runtime.create()
    adapter.reset(1, 0, {"info": {}})
    runtime.controls.action_error = RuntimeError("native failed after physical step")
    with pytest.raises(native.NativeBoundaryError) as error:
        adapter.step(np.zeros(14))
    assert adapter.returned_actions == 0
    assert error.value.counters["take_action_cnt"] == 1 and error.value.counters["physics_steps"] == 2
    runtime.controls.action_error = None
    adapter.step(np.zeros(14))
    runtime.controls.observe_error = RuntimeError("renderer")
    with pytest.raises(native.NativeBoundaryError):
        adapter.observation()
    assert adapter.returned_actions == 1


def test_full_horizon_and_native_success_are_not_replaced_by_check_success(runtime):
    adapter = runtime.create()
    adapter.reset(1, 0, {"info": {}})
    runtime.controls.success = False
    adapter._env.take_action_cnt = 799
    value = adapter.step(np.zeros(14))
    assert value["truncated"] and not value["eval_success"] and value["step_lim"] == 800
    assert ("check_success",) not in runtime.events


def test_normal_native_return_is_counted_before_metadata_error(runtime):
    adapter = runtime.create()
    adapter.reset(1, 0, {"info": {}})
    call = adapter._env.take_action
    def wrapped(*args, **kwargs):
        call(*args, **kwargs)
        runtime.controls.metadata_error = True
    adapter._env.take_action = wrapped
    with pytest.raises(native.NativeBoundaryError, match="metadata failed") as error:
        adapter.step(np.zeros(14))
    assert adapter.returned_actions == 1
    assert error.value.stage == "evidence" and error.value.counters["returned_actions"] == 1
    assert "metadata failed" in error.value.counters_error


def test_instruction_error_has_distinct_post_setup_stage(runtime):
    adapter = runtime.create()
    def broken(*_args):
        raise ValueError("instruction validation")
    adapter._instruction = broken
    with pytest.raises(native.NativeBoundaryError) as error:
        adapter.reset(1, 0, {"info": {}})
    assert error.value.stage == "instruction" and adapter._env is None


@pytest.mark.parametrize("entrypoint", ["expert", "reset"])
@pytest.mark.parametrize("invalid", ["horizon", "timestep"])
def test_contract_failure_is_not_a_random_seed_rejection(runtime, entrypoint, invalid):
    adapter = runtime.create()
    if invalid == "horizon":
        runtime.controls.limit = 20
    else:
        runtime.controls.timestep = float("nan")
    runtime.controls.close_error = RuntimeError("cleanup diagnostic")
    call = adapter.expert if entrypoint == "expert" else lambda seed, slot: adapter.reset(seed, slot, {"info": {}})
    with pytest.raises(native.NativeBoundaryError) as error:
        call(100007, 2)
    assert error.value.stage == "qualification" and error.value.seed == 100007
    assert "cleanup diagnostic" in error.value.cleanup_error
    assert ("expert",) not in runtime.events and adapter._env is None
    assert len(runtime.instances) == 1


def test_original_native_action_error_survives_broken_counter_evidence(runtime):
    adapter = runtime.create()
    adapter.reset(1, 0, {"info": {}})
    def broken(*_args, **_kwargs):
        runtime.controls.metadata_error = True
        raise RuntimeError("original native action failure")
    adapter._env.take_action = broken
    with pytest.raises(native.NativeBoundaryError, match="original native action failure") as error:
        adapter.step(np.zeros(14))
    assert error.value.stage == "take_action" and adapter.returned_actions == 0
    assert error.value.counters["take_action_cnt"] == 0
    assert "metadata failed" in error.value.counters_error
    assert str(error.value.__cause__) == "original native action failure"


def test_original_observation_error_survives_broken_counter_evidence(runtime):
    adapter = runtime.create()
    adapter.reset(1, 0, {"info": {}})
    runtime.controls.observe_error = RuntimeError("original camera failure")
    runtime.controls.metadata_error = True
    with pytest.raises(native.NativeBoundaryError, match="original camera failure") as error:
        adapter.observation()
    assert error.value.stage == "observation" and error.value.counters["returned_actions"] == 0
    assert "metadata failed" in error.value.counters_error


def test_reset_metadata_failure_is_evidence_after_successful_setup(runtime):
    adapter = runtime.create()
    instruction = adapter._instruction
    def wrapped(*args):
        result = instruction(*args)
        runtime.controls.metadata_error = True
        return result
    adapter._instruction = wrapped
    with pytest.raises(native.NativeBoundaryError) as error:
        adapter.reset(1, 0, {"info": {}})
    assert error.value.stage == "evidence" and adapter._env is None
    assert "metadata failed" in error.value.counters_error
    assert error.value.counters["returned_actions"] == 0


def test_worker_ownership_validation_and_constructor_failure_cleanup(runtime, monkeypatch):
    adapter = runtime.create()
    with pytest.raises(RuntimeError, match="one native"):
        runtime.create()
    adapter.close()
    before = Path.cwd()
    def broken(*args):
        raise ValueError("source identity failed")
    monkeypatch.setattr(native, "_load", broken)
    with pytest.raises(ValueError, match="source identity"):
        runtime.create()
    assert Path.cwd() == before and native._ACTIVE is None


def test_action_and_seed_errors_never_reach_native(runtime):
    adapter = runtime.create()
    for seed, slot in [(True, 0), (-1, 0), (2**32, 0), (0, 100)]:
        with pytest.raises(ValueError):
            adapter.expert(seed, slot)
    adapter.reset(1, 0, {"info": {}})
    with pytest.raises(ValueError):
        adapter.step(np.zeros(7))
    assert adapter._env.take_action_cnt == 0 and adapter.returned_actions == 0


def test_asset_evidence_requires_completed_receipt_and_hashes_selected_files(tmp_path, monkeypatch):
    # This receipt test isolates receipt validation; complete bytes and resource
    # parsing are exercised through real snapshots in test_robotwin_evaluation_assets.
    monkeypatch.setattr(native, "AssetSnapshot", lambda *a: SimpleNamespace(
        binding=lambda *a: {"fixture": "content"}, check=lambda: None))
    assets = tmp_path / "assets"
    embodiment = assets / "embodiments/aloha-agilex"
    embodiment.mkdir(parents=True)
    config = embodiment / "config.yml"
    config.write_text("arm_joints: [left, right]\n")
    receipt = {"repository": "TianxingChen/RoboTwin2.0", "revision": native._ASSET_REVISION,
               "archives": native._ARCHIVES, "completed": {"embodiments.zip": False}}
    (assets / "runtime-assets.json").write_text(json.dumps(receipt))
    (assets / "embodiments.zip.revision").write_text(native._ASSET_REVISION)
    task = {"requires_object_assets": False}
    with pytest.raises(ValueError, match="incomplete"):
        native._asset_evidence(tmp_path, task, "easy")
    receipt["completed"]["embodiments.zip"] = True
    (assets / "runtime-assets.json").write_text(json.dumps(receipt))
    before = native._asset_evidence(tmp_path, task, "easy")
    assert before["required_archives"] == ["embodiments.zip"]
    config.write_text("arm_joints: [different]\n")
    after = native._asset_evidence(tmp_path, task, "easy")
    assert before["receipt_sha256"] == after["receipt_sha256"]
    assert before["embodiment_files"] != after["embodiment_files"]
    with pytest.raises(ValueError, match="incomplete"):
        native._asset_evidence(tmp_path, task, "hard")
