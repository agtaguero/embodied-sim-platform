"""Exercise the real semantic core/client ledger without GPU or network sockets."""
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.integration import INPUT_PROFILE, resolve_binding
from local_platform.integration.wire import action_from_tensor
from local_platform.models.policy_client import PolicyClientV2
from local_platform.models.policy_runtime import PolicyCore, PolicyServiceV2, Rejected
from local_platform.rpc import policy_pb2 as p


class SyntheticChunkAdapter:
    """Only checkpoint inference is synthetic; ledger and codecs are production."""
    io_profile = INPUT_PROFILE
    action_dim = 7

    def __init__(self, config):
        self.manifest = {"id": config["binding"]["model_id"]}
        self.manifest_sha256 = config["binding"]["model_manifest_sha256"]
        self.plan = config["integration_plan"]
        self.prediction_horizon = self.plan["prediction_horizon"]
        self.execution_horizon = self.plan["execution_horizon"]
        self.observed_steps, self.seeds = [], []

    def validation_report(self):
        return {"test_only": True}

    def reset(self, seed):
        self.seeds.append(seed)

    def predict_chunk(self, observation, instruction):
        marker = int(observation["images"]["front"]["data"][0, 0, 0])
        self.observed_steps.append(marker)
        return [{"schema_version": "robot-action.v1", "sample_period_s": .05,
                 "groups": [{"name": "arm", "kind": "ee_delta_pose",
                             "values": [marker / 1000., offset / 1000., 0., 0., 0., 0.],
                             "frame": self.plan["target"]["frame"], "reference": "measured",
                             "reference_point": self.plan["target"]["reference_point"], "units": "m,rad"},
                            {"name": "gripper", "kind": "gripper_direction", "values": [0.],
                             "units": "direction", "positive": "close"}]}
                for offset in range(self.prediction_horizon)]


def observation(plan, marker):
    return {"schema_version": "robot-observation.v1",
            "images": {role: {"data": np.full((256, 256, 3), marker, np.uint8),
                              "role": role, "orientation": "libero_raw"} for role in ("front", "wrist")},
            "state": {"arm": {"kind": "ee_pose", "values": [0., 0., .5, 0., 0., 0., 1.],
                              "frame": plan["target"]["frame"], "reference_point": plan["target"]["reference_point"],
                              "units": "m,xyzw"},
                      "gripper": {"kind": "gripper_opening", "values": [.5], "units": "fraction"}},
            "frames": {"world_from_robot_base": np.eye(4)}, "instruction": "move a block",
            "provenance": {"benchmark": "libero", "robot": "Panda", "controlled_arm": "right"}}


def test_semantic_chunk_ledger_replays_without_consuming_and_keeps_source_observation(monkeypatch):
    monkeypatch.setattr("local_platform.vla.policy.VLAPolicy", SyntheticChunkAdapter)
    model = {"id": "chunk-model", "algorithm": "pi05-libero", "status": "READY", "model_kind": "vision_language_action"}
    plan = resolve_binding(model, {"benchmark_id": "libero", "id": "chunk-task", "suite": "libero_10"})
    assert plan["execution_horizon"] == 5
    config = {"vla_key": "pi05-libero", "max_contexts": 1, "token": "synthetic-chunk-ledger-token",
              "integration_plan": plan,
              "scope": {"project_id": "local", "run_id": "run", "attempt_id": "attempt", "shard_id": "shard", "policy_epoch": "epoch"},
              "binding": {"model_id": model["id"], "model_manifest_sha256": "a" * 64,
                          "policy_runtime_release_id": "test-only", "policy_adapter_release_id": "test-only",
                          "io_profile_id": INPUT_PROFILE, "execution_profile_id": "test-only"}}
    core = PolicyCore(config)
    service = PolicyServiceV2(core, plan)
    client = PolicyClientV2("127.0.0.1:1", config["scope"], config["binding"], config["token"], plan)
    # Swap only the socket boundary. Production client request construction,
    # v2 wrapping, service/core execution, decoding and identity checks all run.
    client.stub = SimpleNamespace(**{name: (lambda request, _handler=handler, **_: _handler(request))
        for name, handler in (("Describe", service._describe), ("OpenEpisode", core.open),
                              ("Act", service._act), ("GetActionResult", service._query), ("CloseEpisode", core.close))})
    try:
        client.describe()
        context = client.open_episode("env", "case", policy_seed=42)
        chunk_ids = []
        for sequence in range(1, 13):
            obs = observation(plan, sequence)
            result = client.act_observation(context, "env", "case", sequence, obs,
                                           instruction=obs["instruction"], task_id=plan["task_id"])
            replay = client.act_observation(context, "env", "case", sequence, obs,
                                           instruction=obs["instruction"], task_id=plan["task_id"])
            offset = (sequence - 1) % 5
            source_sequence = sequence - offset
            assert result.action == replay.action
            assert result.payload_sha256 == replay.payload_sha256
            assert result.chunk_offset == offset
            assert result.action["source_observation_seq"] == source_sequence
            assert result.action["groups"][0]["values"][:2] == [source_sequence / 1000., offset / 1000.]
            assert len(core.adapter.observed_steps) == (sequence - 1) // 5 + 1
            chunk_ids.append(result.chunk_id)
            # Mutating a caller-owned decoded dictionary cannot corrupt cache.
            replay.action["groups"][0]["values"][0] = 999.
            cache = client._call("GetActionResult", p.GetActionResultRequest(header=client._header(),
                context_id=context, episode=p.EpisodeKey(env_id="env", episode_id="case"), inference_seq=sequence), 1.).cache
            assert cache.status == p.COMPLETED
            assert action_from_tensor(cache.action.environment_action) == result.action
            assert cache.action.payload_sha256 == result.payload_sha256
        assert core.adapter.observed_steps == [1, 6, 11]
        assert len(set(chunk_ids)) == 3
        assert chunk_ids[:5] == [chunk_ids[0]] * 5
        assert chunk_ids[5:10] == [chunk_ids[5]] * 5
        changed = observation(plan, 99)
        with pytest.raises(Rejected) as error:
            client.act_observation(context, "env", "case", 12, changed,
                                   instruction=changed["instruction"], task_id=plan["task_id"])
        assert error.value.error.code == "INFERENCE_SEQUENCE_CONFLICT"
        assert core.adapter.observed_steps == [1, 6, 11]
        client.close_episode(context, "env", "case")
        next_context = client.open_episode("env", "next-case", policy_seed=43)
        fresh = observation(plan, 21)
        first = client.act_observation(next_context, "env", "next-case", 1, fresh,
                                      instruction=fresh["instruction"], task_id=plan["task_id"])
        assert first.chunk_offset == 0 and first.action["source_observation_seq"] == 1
        assert first.chunk_id not in chunk_ids
        assert core.adapter.seeds == [42, 43] and core.adapter.observed_steps == [1, 6, 11, 21]
        client.close_episode(next_context, "env", "next-case")
    finally:
        client.close()
