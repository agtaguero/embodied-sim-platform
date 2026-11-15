"""Real tiny asset trees at the evaluation/probe boundary, without simulation."""
import json
import os
from types import SimpleNamespace

import pytest

from local_platform.robotwin_execution import assets, native, probe, reference
from local_platform.generation import robotwin_generation_assets as inventory
from tests.native_execution.robotwin_asset_fixtures import mutate
from tests.native_execution.test_robotwin_locked_evaluator import Environment


@pytest.mark.parametrize("relative", [
    "assets/objects/bottle/model_data.json",
    "assets/objects/bottle/texture.png",
    "assets/background_texture/seen/0.png",
])
def test_changed_bytes_invalidate_evaluation_binding_even_with_restored_mtime(robotwin_asset_fixtures_source, relative):
    before = assets.AssetSnapshot(robotwin_asset_fixtures_source, "hard")
    mutate(robotwin_asset_fixtures_source / relative)
    after = assets.AssetSnapshot(robotwin_asset_fixtures_source, "hard")
    assert before.binding(robotwin_asset_fixtures_source, "hard") != after.binding(robotwin_asset_fixtures_source, "hard")
    with pytest.raises(ValueError, match="changed"):
        before.check()


def write_receipt(robotwin_asset_fixtures_source):
    directory = robotwin_asset_fixtures_source / "assets"
    receipt = {"repository": "TianxingChen/RoboTwin2.0", "revision": native._ASSET_REVISION,
               "archives": native._ARCHIVES, "completed": {name: True for name in native._ARCHIVES}}
    (directory / "runtime-assets.json").write_text(json.dumps(receipt))
    for name in native._ARCHIVES:
        (directory / (name + ".revision")).write_text(native._ASSET_REVISION)


def test_asset_evidence_contains_complete_current_content(robotwin_asset_fixtures_source):
    write_receipt(robotwin_asset_fixtures_source)
    before = native._asset_evidence(robotwin_asset_fixtures_source, {}, "hard")
    assert before["content"] == inventory.asset_identity(robotwin_asset_fixtures_source, "randomized")
    mutate(robotwin_asset_fixtures_source / "assets/objects/bottle/model_data.json")
    after = native._asset_evidence(robotwin_asset_fixtures_source, {}, "hard")
    assert after["content"] != before["content"]
    assert after["receipt_sha256"] == before["receipt_sha256"]


def test_batch_hashes_once_per_condition_without_cross_request_cache(robotwin_asset_fixtures_source, monkeypatch):
    reads = []
    original = inventory._read

    def counted(*args):
        reads.append(args[1])
        return original(*args)

    monkeypatch.setattr(inventory, "_read", counted)
    monkeypatch.setattr(native.importlib.metadata, "distributions", lambda: [])
    monkeypatch.setattr(probe, "runtime_identity", lambda src, task, difficulty, **kwargs:
                        kwargs["asset_snapshot"].binding(src, difficulty))
    from local_platform.runners import robotwin
    monkeypatch.setattr(robotwin, "source_identity", lambda _: {"source_path": str(robotwin_asset_fixtures_source)})
    configurations = [{"task_id": "fixture", "difficulty": d} for d in ["easy", "hard"] * 50]
    result = probe.batch_identity(robotwin_asset_fixtures_source, configurations)
    assert len(result["items"]) == 100 and reads == ["clean", "randomized"]
    probe.batch_identity(robotwin_asset_fixtures_source, configurations[:1])
    assert reads == ["clean", "randomized", "clean"]


def test_batch_rejects_changes_after_cached_identity(robotwin_asset_fixtures_source, monkeypatch):
    from local_platform.runners import robotwin
    monkeypatch.setattr(robotwin, "source_identity", lambda _: {"source_path": str(robotwin_asset_fixtures_source)})
    monkeypatch.setattr(native.importlib.metadata, "distributions", lambda: [])

    def changed(src, task, difficulty, **kwargs):
        binding = kwargs["asset_snapshot"].binding(src, difficulty)
        mutate(robotwin_asset_fixtures_source / "assets/objects/bottle/model_data.json")
        return binding

    monkeypatch.setattr(probe, "runtime_identity", changed)
    with pytest.raises(ValueError, match="changed"):
        probe.batch_identity(robotwin_asset_fixtures_source, [{"task_id": "fixture", "difficulty": "easy"}])


def test_swallowed_native_callback_error_cannot_restore_guard(robotwin_asset_fixtures_source):
    guard = assets.AssetSnapshot(robotwin_asset_fixtures_source, "hard")
    client = reference.PolicyClient(SimpleNamespace(prepare_case=lambda **kw: None), asset_guard=guard)
    path = robotwin_asset_fixtures_source / "assets/objects/bottle/model_data.json"
    raw, stamp = path.read_bytes(), path.stat()
    mutate(path)
    with pytest.raises(ValueError, match="changed"):
        client.call(func_name="prepare_case", obs={})
    path.write_bytes(raw)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(ValueError, match="changed"):
        guard.check()
    assert client.callback_errors and not client.trials


def test_trial_end_and_optional_tree_restore_are_guarded(robotwin_asset_fixtures_source):
    guard = assets.AssetSnapshot(robotwin_asset_fixtures_source, "hard")
    directory = robotwin_asset_fixtures_source / "assets/textures"
    directory.mkdir()
    directory.rmdir()
    client = reference.PolicyClient(object(), asset_guard=guard)
    with pytest.raises(ValueError, match="changed"):
        client.call(func_name="trial_end", obs={"success": True})
    assert not client.trials and client.callback_errors


def test_configuration_cannot_borrow_other_condition_snapshot(robotwin_asset_fixtures_source):
    snapshot = assets.AssetSnapshot(robotwin_asset_fixtures_source, "easy")
    with pytest.raises(ValueError, match="does not match"):
        snapshot.binding(robotwin_asset_fixtures_source, "hard")


def test_evaluator_return_cannot_publish_changed_assets_even_without_callbacks(robotwin_asset_fixtures_source, tmp_path, monkeypatch):
    from local_platform.runners import robotwin
    closed = []
    env = SimpleNamespace(test_num=1, close_env=lambda **kw: closed.append(kw))

    def run(*args, **kwargs):
        path = robotwin_asset_fixtures_source / "assets/objects/bottle/model_data.json"
        original, stamp = path.read_bytes(), path.stat()
        mutate(path)
        path.write_bytes(original)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return 100001, 1

    robotwin_locked_evaluator_evaluator = SimpleNamespace(
        load_task_args=lambda _: ({"camera": {"head_camera_type": "D435"}}, "aloha-agilex"),
        resolve_eval_instruction=lambda *_: "seen", get_camera_config=lambda _: {"w": 320, "h": 240},
        class_decorator=lambda _: env, eval_remote_policy=run)
    monkeypatch.setattr(native, "inspect_runtime", lambda *a, **kw:
                        (robotwin_asset_fixtures_source, {}, {"native_task_config": "demo_clean"}, {}))
    monkeypatch.setattr(robotwin, "_activate", lambda _: None)
    monkeypatch.setattr(reference, "load_evaluator", lambda _: robotwin_locked_evaluator_evaluator)
    with pytest.raises(ValueError, match="changed"):
        reference.evaluate(robotwin_asset_fixtures_source, "fixture", "easy", object(), tmp_path, episodes=1)
    assert closed == [{"clear_cache": True}]


def test_change_and_restore_during_embodiment_receipt_read_is_rejected(robotwin_asset_fixtures_source, monkeypatch):
    write_receipt(robotwin_asset_fixtures_source)
    original_sha = native._sha
    config = robotwin_asset_fixtures_source / inventory.ROBOT / "config.yml"

    def race(path):
        if path != config:
            return original_sha(path)
        raw, stamp = path.read_bytes(), path.stat()
        path.write_bytes(raw + b"# changed during read\n")
        value = original_sha(path)
        path.write_bytes(raw)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return value

    monkeypatch.setattr(native, "_sha", race)
    with pytest.raises(ValueError, match="changed"):
        native._asset_evidence(robotwin_asset_fixtures_source, {}, "hard")


def test_locked_evaluator_cannot_hide_asset_callback_failure(robotwin_locked_evaluator_evaluator, robotwin_asset_fixtures_source, tmp_path, monkeypatch):
    import numpy as np
    from local_platform.runners import robotwin

    env = Environment()
    args = {"camera": {"head_camera_type": "fixture"}, "clear_cache_freq": 5,
            "render_freq": 0, "task_name": "stack_blocks_two", "policy_name": "pi05",
            "task_config": "demo_clean", "ckpt_setting": "official"}
    monkeypatch.setattr(robotwin_locked_evaluator_evaluator, "load_task_args", lambda _: (args, "aloha-agilex"))
    monkeypatch.setattr(robotwin_locked_evaluator_evaluator, "class_decorator", lambda _: env)
    monkeypatch.setattr(robotwin_locked_evaluator_evaluator, "get_camera_config", lambda _: {"w": 320, "h": 240})
    monkeypatch.setattr(robotwin_locked_evaluator_evaluator, "resolve_eval_instruction", lambda *_: "seen")
    monkeypatch.setattr(native, "inspect_runtime", lambda *a, **kw:
                        (robotwin_asset_fixtures_source, {}, {"native_task_config": "demo_clean"}, {}))
    monkeypatch.setattr(robotwin, "_activate", lambda _: None)
    monkeypatch.setattr(reference, "load_evaluator", lambda _: robotwin_locked_evaluator_evaluator)

    def predict(_):
        mutate(robotwin_asset_fixtures_source / "assets/objects/bottle/model_data.json")
        return np.zeros((50, 14), np.float32)

    policy = SimpleNamespace(prepare_case=lambda **kw: None, reset=lambda: None, predict_chunk=predict)
    with pytest.raises(ValueError, match="changed"):
        reference.evaluate(robotwin_asset_fixtures_source, "stack_blocks_two", "easy", policy, tmp_path, episodes=1)
    # The unchanged upstream evaluator ignores trial_end errors and returns a
    # success. The platform's final guard must reject that result after cleanup.
    assert env.test_num == env.suc == 1
    assert env.events[-1] == ("close", 100000, True)
