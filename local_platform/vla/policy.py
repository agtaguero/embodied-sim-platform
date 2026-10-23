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
        if config.get("integration_plan") is not None:
            from local_platform.integration import INPUT_PROFILE, validate_binding
            plan = validate_binding(config["integration_plan"])
            if plan["model_id"] != self.manifest["id"] or plan["algorithm"] != key:
                raise ValueError("Integration plan differs from the loaded model")
            self.io_profile = INPUT_PROFILE
            # A new observation triggers inference after each target step on
            # cross-controller bindings. Do not consume an old 20 Hz chunk as
            # though a variable-duration trajectory were a source control tick.
            self.execution_horizon = plan["execution_horizon"]
        if not 1 <= self.execution_horizon <= self.prediction_horizon <= 100:
            raise ValueError("Unbounded or invalid model chunk horizons")

    def reset(self, seed):
        self.native.reset(seed)

    def predict_chunk(self, observation, instruction):
        chunk = np.asarray(self.native.predict_chunk(observation, instruction), dtype="<f4")
        if (chunk.shape != (self.prediction_horizon, 7) or not np.isfinite(chunk).all()
                or np.any(np.abs(chunk) > 1.000001)):
            raise ValueError("VLA output differs from the registered finite, normalized LIBERO action contract")
        return np.ascontiguousarray(chunk)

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
        self.reset(42)
        chunk = self.predict_chunk(observation, metadata["instruction"])
        return {"valid": True, "model_kind": self.model_kind, "manifest_sha256": self.manifest_sha256,
                "weights_sha256": self.weights_sha256, "observation_fixture_sha256": metadata["sha256"],
                "fixture_metadata_sha256": metadata_sha256,
                "prediction_horizon": self.prediction_horizon, "execution_horizon": self.execution_horizon,
                "adapter_metadata": self.native.metadata, "actual_forward_action_chunk": chunk.tolist(),
                "validation_scope": "Real native observation and checkpoint forward pass; not a benchmark score"}
