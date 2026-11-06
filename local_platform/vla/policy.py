"""Model-side wrapper for three explicitly registered public VLA adapters."""
import importlib
import os

import numpy as np

from .artifacts import read_json, digest, validate_installation, verify_source, file_sha256
from .catalog import MODELS, ROOT, paths
from .profile import IO_PROFILE, OBSERVATIONS


class VLAPolicy:
    model_kind = "vision_language_action"
    action_dim = 7
    action_limit = 1.0
    io_profile = IO_PROFILE
    observation_specs = OBSERVATIONS

    def __init__(self, config):
        from .benchmark_policy import configuration
        self.benchmark_policy = configuration(config)
        key = config["vla_key"]
        definition, locations = MODELS[key], paths(key)
        self.manifest = read_json(config["manifest_path"])
        self.manifest_sha256 = digest(self.manifest)
        if self.manifest.get("algorithm") != key:
            raise ValueError("Model and adapter algorithm differ")
        installation, self.weights_sha256 = validate_installation(locations["checkpoint_dir"], key, verify_bytes=True)
        if self.weights_sha256 != self.manifest["weights_sha256"] or digest(installation) != self.manifest["installation_sha256"]:
            raise ValueError("Model artifacts no longer match their frozen manifest")
        verify_source(locations["source_path"], installation["source_revision"])
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ.setdefault("XLA_PYTHON_CLIENT_PREALLOCATE", "false")
        adapter = importlib.import_module("local_platform.vla." + definition["module"]).Adapter
        self.native = adapter(locations["checkpoint_dir"], locations["source_path"], device="cuda:0")
        self.prediction_horizon = self.native.prediction_horizon
        self.execution_horizon = self.native.execution_horizon
        self.integration_plan = None
        if config.get("integration_plan") is not None:
            from local_platform.integration import INPUT_PROFILE, validate_binding
            plan = validate_binding(config["integration_plan"], require_current=True)
            if plan["model_id"] != self.manifest["id"] or plan["algorithm"] != key:
                raise ValueError("Integration plan differs from the loaded model")
            self.integration_plan = plan
            self.io_profile = INPUT_PROFILE
            # Generic observations have named physical state/image groups, not
            # the checkpoint's five fixed tensor descriptors.
            self.observation_specs = None
            # A new observation triggers inference after each target step on
            # cross-controller bindings. Do not consume an old 20 Hz chunk as
            # though a variable-duration trajectory were a source control tick.
            self.execution_horizon = plan["execution_horizon"]
        if not 1 <= self.execution_horizon <= self.prediction_horizon <= 100:
            raise ValueError("Unbounded or invalid model chunk horizons")

    def reset(self, seed):
        self.native.reset(seed)

    def reset_episode(self):
        """Clear temporal state while keeping the task's random stream alive."""
        self.native.reset_episode()

    def export_rng_state(self):
        from .rng_state import export_state
        return export_state(self.native, self.manifest["algorithm"])

    def restore_rng_state(self, state):
        from .rng_state import restore_state
        restore_state(self.native, self.manifest["algorithm"], state)

    def _native_predict_chunk(self, observation, instruction):
        chunk = np.asarray(self.native.predict_chunk(observation, instruction), dtype="<f4")
        if (chunk.shape != (self.prediction_horizon, 7) or not np.isfinite(chunk).all()
                or np.any(np.abs(chunk) > 1.000001)):
            raise ValueError("VLA output differs from the registered finite, normalized LIBERO action contract")
        return np.ascontiguousarray(chunk)

    def predict_chunk(self, observation, instruction=None):
        if self.integration_plan is None:
            return self._native_predict_chunk(observation, instruction)
        from .checkpoint_bridge import prepare_observation, decode_actions
        model_observation = observation
        if getattr(self, "benchmark_policy", None) is not None:
            from .benchmark_policy import checkpoint_observation
            model_observation = checkpoint_observation(observation)
        native_observation = prepare_observation(model_observation, self.integration_plan)
        if instruction is not None and instruction != observation["instruction"]:
            raise ValueError("Instruction differs from the bound robot observation")
        chunk = self._native_predict_chunk(native_observation, observation["instruction"])
        return decode_actions(chunk, observation, self.integration_plan)

    def validation_report(self):
        fixture = ROOT / ".local-data/vla-fixtures/libero10-task0-init0.npz"
        metadata_sha256 = file_sha256(fixture.with_suffix(".json"))
        if metadata_sha256 != self.manifest["fixture_metadata_sha256"]:
            raise ValueError("Frozen validation language/task metadata changed")
        metadata = read_json(fixture.with_suffix(".json"))
        if file_sha256(fixture) != metadata["sha256"] or metadata["sha256"] != self.manifest["observation_fixture_sha256"]:
            raise ValueError("Native validation observation changed")
        with np.load(fixture, allow_pickle=False) as stored:
            observation = {name: np.array(stored[name], copy=True) for name in OBSERVATIONS}
        from .checkpoint_bridge import (CHECKPOINT_PROFILE, mapping_for_benchmark, action_mapping,
                                        native_fixture_observation, prepare_observation, decode_actions)
        generic = native_fixture_observation(observation, metadata["instruction"])
        native_plan = {"checkpoint_profile": CHECKPOINT_PROFILE, "benchmark_id": "libero",
                       "robot_id": "Panda", "controlled_arm": "right",
                       "observation_mapping": mapping_for_benchmark("libero", "Panda", "right"),
                       "action_mapping": action_mapping()}
        restored = prepare_observation(generic, native_plan)
        for name in OBSERVATIONS:
            if restored[name].dtype != observation[name].dtype or not np.array_equal(restored[name], observation[name]):
                raise ValueError("Generic LIBERO bridge changed the frozen native input")
        self.reset(42)
        # One real forward pass covers both paths: the generic input was proven
        # exact above and the same native chunk is decoded below.
        chunk = self._native_predict_chunk(restored, metadata["instruction"])
        generic_actions = decode_actions(chunk, generic, native_plan)
        return {"valid": True, "model_kind": self.model_kind, "manifest_sha256": self.manifest_sha256,
                "weights_sha256": self.weights_sha256, "observation_fixture_sha256": metadata["sha256"],
                "fixture_metadata_sha256": metadata_sha256,
                "prediction_horizon": self.prediction_horizon, "execution_horizon": self.execution_horizon,
                "adapter_metadata": self.native.metadata, "actual_forward_action_chunk": chunk.tolist(),
                "generic_bridge_validation": {"checkpoint_profile": CHECKPOINT_PROFILE,
                    "observation_schema": generic["schema_version"], "action_schema": "robot-action.v1",
                    "native_observation_exact": True, "actual_forward_count": 1,
                    "decoded_action_count": len(generic_actions), "decoded_actions_sha256": digest(generic_actions),
                    "scope": "Native LIBERO fixture parity and physical-action decoding; transfer calibration is experimental"},
                "validation_scope": "Real native observation and checkpoint forward pass; not a benchmark score"}
