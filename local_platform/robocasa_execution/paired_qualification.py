"""Qualify the RoboCasa fork on a fresh PandaOmron reset from its simulator."""
import json
import time
from pathlib import Path

from local_platform.benchmarks.context import training_provenance
from local_platform.cluster_execution.qualification_capture import capture
from local_platform.native.runtime_identity import runtime_identity
from . import model_registry as registry
from . import policy


def qualify(invocation, context, settings):
    deadline = min(context.deadline, time.monotonic() + settings.get("validation_timeout", 1800))
    model_id = invocation["model_id"]
    folder = context.output / "qualification" / "models" / model_id
    folder.mkdir(parents=True)
    binding_path = Path(settings["binding_path"])
    binding = registry.bounded_json(binding_path)
    registry.verify_binding_identity(binding, settings, context.simulator.rpc.call("interpreter_sha256"))
    identity = policy.binding_identity(binding)
    model_root = Path(context.model_mount["mount_root"])
    checkpoint = Path(binding["model_root"])
    tokenizer = Path(binding["tokenizer_path"])
    if (not checkpoint.is_relative_to(model_root) or not tokenizer.is_relative_to(model_root)
            or binding["python"] != settings["model_python"]):
        raise ValueError("RoboCasa qualification requires the registered model mount and interpreter")

    observation_path = folder / "robocasa-observation.json"
    native_path = folder / "robocasa-native.json"
    context.report({"phase": "native_observation", "model_id": model_id})
    capture(context, [settings["native_python"], "-m", "local_platform.robocasa_execution.model_registry",
                      "capture", "--source", settings["native_source"], "--output", str(observation_path),
                      "--report", str(native_path), "--parent-pid", "supervisor"], folder, policy.QUALIFICATION_PARENT_ENV, deadline)
    native = registry.bounded_json(native_path)
    observation = registry.bounded_json(observation_path)
    registry._verify_native(native, observation, settings, runtime_identity(settings["native_python"]), observation_path)

    context.report({"phase": "checkpoint_forward", "model_id": model_id})
    forward = context.simulator.rpc.call("qualify", observation, deadline - time.monotonic())
    registry._verify_forward(forward, binding, observation)
    registry.atomic_json(folder / "robocasa-forward.json", forward)
    proof = {"schema": "paired-robocasa-qualification.v1", "model_id": model_id, "identity_sha256": identity,
             "source_inputs": context.envelope["payload"]["source_inputs"],
             "policy_image": context.envelope["profile_snapshot"]["topology"]["policy_image"],
             "observation_sha256": native["observation_sha256"], "task_id": native["task_id"], "seed": native["seed"],
             "actions_sha256": forward["forward"]["actions_sha256"], "shape": forward["shape"]}
    registry.atomic_json(folder / "robocasa-request.json", proof)
    name = invocation.get("name") or "Official RoboCasa Pi0.5 PandaOmron"
    model = {"id": model_id, "name": name, "algorithm": registry.ALGORITHM, "model_kind": "vision_language_action",
             "benchmark_id": "robocasa", "training": training_provenance("robocasa"), "status": "READY",
             "execution_profile": registry.PROFILE, "io_profile_id": registry.PROFILE, "model_ready": True,
             "native_control_verified": False, "identity_sha256": identity,
             "manifest_sha256": registry.digest(proof), "weights_sha256": binding["checkpoint_manifest_sha256"]}
    record = {**{k: settings[k] for k in registry.PATH_FIELDS}, "model_id": model_id, "model_name": name,
              "binding": binding, "identity_sha256": identity}
    spec = json.loads((policy.SPECIFICATION / "checkpoint.json").read_bytes())
    inputs = [binding_path, tokenizer, settings["native_python"], checkpoint / "installation.json"]
    inputs.extend(checkpoint / row["path"] for row in spec["files"])
    return model, record, inputs
