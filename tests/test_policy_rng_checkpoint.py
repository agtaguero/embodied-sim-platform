"""Private RNG persistence and fresh-session continuation without GPU inference."""
import copy
import hashlib
from pathlib import Path
import random

import numpy as np
import pytest

from local_platform.policy_runtime import PolicyCore, Rejected
from local_platform.rpc import policy_pb2 as p
from local_platform.vla import rng_checkpoint as checkpoint
from local_platform.vla.rng_state import export_state, restore_state
from test_libero_benchmark_policy import benchmark_configuration, rollout_one
from test_policy_rng_codec import native_model, draw, preserve_global_rngs


def checkpoint_configuration(directory, algorithm="pi05-libero", restore=None):
    config, adapter = benchmark_configuration()
    config.update(vla_key=algorithm, benchmark_rng_directory=str(directory))
    if restore is not None:
        config["benchmark_rng_restore"] = restore
    adapter.samples = []
    def reset(seed):
        random.seed(seed)
        np.random.seed(seed)
        adapter.native = native_model(algorithm, seed)
    def predict(obs, instruction):
        sample = draw(adapter.native, algorithm)
        adapter.samples.append(sample)
        # Native mock output need not encode the RNG to prove exact state.
        return [{"schema_version": "robot-action.v1", "sample_period_s": .05,
            "groups": [{"name": "arm", "kind": "ee_delta_pose", "values": [0.] * 6,
                "units": "m,rad", "frame": "world", "reference": "measured",
                "reference_point": "gripper0_grip_site_position_robot0_right_hand_orientation"},
                {"name": "gripper", "kind": "gripper_direction", "values": [0.],
                 "units": "direction", "positive": "close"}]}] * adapter.prediction_horizon
    def validation():
        reset(42)
        draw(adapter.native, algorithm)
        return {"test_only": True}
    adapter.reset, adapter.predict_chunk, adapter.validation_report = reset, predict, validation
    adapter.reset_episode = lambda: None
    adapter.export_rng_state = lambda: export_state(adapter.native, algorithm)
    adapter.restore_rng_state = lambda state: restore_state(adapter.native, algorithm, state)
    return config, adapter


@pytest.mark.parametrize("algorithm", ["pi05-libero", "groot17-libero10", "oft-libero10"])
def test_close_checkpoint_restores_next_episode_random_stream_in_fresh_session(tmp_path, algorithm):
    config, adapter = checkpoint_configuration(tmp_path / "first", algorithm)
    core = PolicyCore(config, adapter=adapter)
    rollout_one(core, "case-0")
    descriptor = checkpoint.checkpoint_descriptor(checkpoint.checkpoint_path(tmp_path / "first", "case-0"))
    document = checkpoint.read_checkpoint(descriptor, core.benchmark_rng_binding)
    assert document["schema"] == checkpoint.SCHEMA and document["episode_id"] == "case-0"
    assert descriptor["size_bytes"] <= checkpoint.MAX_BYTES
    assert Path(descriptor["path"]).stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "first").stat().st_mode & 0o777 == 0o700
    rollout_one(core, "case-1")
    expected = adapter.samples[-1]
    fresh_config, fresh_adapter = checkpoint_configuration(tmp_path / "second", algorithm, descriptor)
    fresh = PolicyCore(fresh_config, adapter=fresh_adapter)
    rollout_one(fresh, "case-1")
    assert fresh_adapter.samples == [expected]
    assert fresh.validation["benchmark_rng_checkpoint"]["restored"] is True
    assert fresh.validation["benchmark_rng_checkpoint"]["restore_sha256"] == descriptor["sha256"]


def test_close_is_idempotent_and_pending_inference_never_saves_rng(tmp_path):
    config, adapter = checkpoint_configuration(tmp_path / "state")
    core = PolicyCore(config, adapter=adapter)
    key, header = p.EpisodeKey(env_id="env-0", episode_id="case-0"), p.Header(scope=core.scope)
    context = core.open(p.OpenEpisodeRequest(header=header, episode=key, policy_seed=10000)).opened.context_id
    request = p.CloseEpisodeRequest(header=header, episode=key, context_id=context)
    core.contexts[context].pending = p.Pending(inference_seq=1)
    with pytest.raises(Rejected) as error:
        core.close(request)
    assert error.value.error.code == "BUSY" and list((tmp_path / "state").iterdir()) == []
    core.contexts[context].pending = None
    assert core.close(request).closed.already_closed is False
    saved = checkpoint.checkpoint_descriptor(tmp_path / "state/case-0.json")
    assert core.close(request).closed.already_closed is True
    assert checkpoint.checkpoint_descriptor(tmp_path / "state/case-0.json") == saved


@pytest.mark.parametrize("change", ["hash", "task", "weights", "model", "seed", "profile", "algorithm", "bytes", "schema"])
def test_restore_rejects_tampered_or_different_execution_identity(tmp_path, change):
    config, adapter = checkpoint_configuration(tmp_path / "state")
    core = PolicyCore(config, adapter=adapter)
    rollout_one(core, "case-0")
    descriptor = checkpoint.checkpoint_descriptor(tmp_path / "state/case-0.json")
    binding = copy.deepcopy(core.benchmark_rng_binding)
    if change == "hash": descriptor["sha256"] = "f" * 64
    elif change in {"task", "weights", "model", "seed", "profile", "algorithm"}:
        key = {"task": "task_id", "weights": "weights_sha256", "model": "model_manifest_sha256",
               "seed": "seed", "profile": "profile_id", "algorithm": "algorithm"}[change]
        binding[key] = 4 if change == "seed" else "e" * 64 if change in {"weights", "model"} else "different"
    elif change == "bytes": Path(descriptor["path"]).write_bytes(b"{}")
    elif change == "schema": descriptor["schema"] = "wrong"
    with pytest.raises(ValueError): checkpoint.read_checkpoint(descriptor, binding)


def test_checkpoint_output_cannot_escape_by_symlink_or_filename_and_never_overwrites(tmp_path):
    config, adapter = checkpoint_configuration(tmp_path / "state")
    core = PolicyCore(config, adapter=adapter)
    state, binding = adapter.export_rng_state(), core.benchmark_rng_binding
    descriptor = checkpoint.write_checkpoint(tmp_path / "state", "case-0", binding, state)
    with pytest.raises(FileExistsError): checkpoint.write_checkpoint(tmp_path / "state", "case-0", binding, state)
    assert checkpoint.read_checkpoint(descriptor)["state"] == state
    (tmp_path / "alias").symlink_to(tmp_path / "state", target_is_directory=True)
    with pytest.raises((OSError, ValueError)):
        checkpoint.write_checkpoint(tmp_path / "alias", "case-1", binding, state)
    (tmp_path / "linked.json").symlink_to(descriptor["path"])
    for path in (tmp_path / "linked.json", tmp_path / "alias/case-0.json"):
        with pytest.raises((OSError, ValueError)):
            checkpoint.read_checkpoint({"path": str(path), "sha256": descriptor["sha256"]})
    with pytest.raises(ValueError): checkpoint.write_checkpoint(tmp_path / "state", "../escape", binding, state)
    assert sorted(path.name for path in (tmp_path / "state").iterdir()) == ["case-0.json"]


def test_checkpoint_reader_rejects_oversized_and_nonprivate_files(tmp_path):
    path = tmp_path / "bad.json"
    for data, mode in ((b"x" * (checkpoint.MAX_BYTES + 1), 0o600), (b"{}", 0o644)):
        path.write_bytes(data)
        path.chmod(mode)
        with pytest.raises(ValueError):
            checkpoint.read_checkpoint({"path": str(path), "sha256": hashlib.sha256(data).hexdigest()})


def test_checkpoint_failure_does_not_falsely_close_or_overwrite_episode(tmp_path):
    config, adapter = checkpoint_configuration(tmp_path / "state")
    core = PolicyCore(config, adapter=adapter)
    path = tmp_path / "state/case-0.json"
    path.write_text("existing evidence")
    key, header = p.EpisodeKey(env_id="env-0", episode_id="case-0"), p.Header(scope=core.scope)
    context = core.open(p.OpenEpisodeRequest(header=header, episode=key, policy_seed=10000)).opened.context_id
    with pytest.raises(Rejected) as error:
        core.close(p.CloseEpisodeRequest(header=header, episode=key, context_id=context))
    assert error.value.error.code == "RNG_CHECKPOINT_FAILED"
    assert core.contexts[context].closed is False and path.read_text() == "existing evidence"
    assert sorted(p.name for p in path.parent.iterdir()) == ["case-0.json"]
