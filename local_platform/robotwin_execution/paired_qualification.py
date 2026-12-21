"""Qualify the unchanged OpenPI adapter on an observation from its allocated RoboTwin companion."""
import time
from pathlib import Path

from local_platform.benchmarks.context import training_provenance
from local_platform.cluster_execution.qualification_capture import capture, paired_binding
from . import model_registry as registry
from . import policy


def qualify(invocation, context, settings):
    deadline = min(context.deadline, time.monotonic() + settings.get("validation_timeout", 1800))
    model_id = invocation["model_id"]
    folder = context.output / "qualification" / "models" / model_id
    folder.mkdir(parents=True)
    paths = {k: folder / ("robotwin-" + k + ".json") for k in ("observation", "native", "forward", "request")}
    binding_path = Path(settings["binding_path"])
    raw = registry.bounded_json(binding_path, maximum=4 * 1024**2)
    binding = paired_binding(context, settings, raw)
    model_root = Path(binding["model_root"])
    if binding.get("checkpoint_root") != str(model_root / policy.CHECKPOINT_PREFIX):
        raise ValueError("RoboTwin requires the bound official checkpoint directory")
    identity = policy.binding_identity(binding)
    args = [settings["native_python"], "-m", "local_platform.robotwin_execution.model_registry", "capture",
            "--source", settings["native_source"], "--output", str(paths["observation"]), "--report", str(paths["native"]),
            "--parent-pid", "supervisor"]
    context.report({"phase": "native_observation", "model_id": model_id})
    capture(context, args, folder, policy.QUALIFICATION_PARENT_ENV, deadline)
    observation = registry.bounded_json(paths["observation"], maximum=16 * 1024**2)
    native = registry.bounded_json(paths["native"], maximum=4 * 1024**2)
    from local_platform.cluster_execution.pod import child_environment
    registry.verify_observation(native, observation, paths["observation"], settings,
                                registry._runtime_identity(settings["native_python"]), child_environment(context.environment))
    context.report({"phase": "checkpoint_forward", "model_id": model_id})
    report = context.simulator.rpc.call("qualify", observation, deadline - time.monotonic())
    registry._verify_forward(report, binding, observation)
    registry.atomic_json(paths["forward"], report)
    proof = {"schema": "paired-robotwin-qualification.v1", "model_id": model_id,
             "identity_sha256": identity, "config": settings, "source_inputs": context.envelope["payload"]["source_inputs"],
             "policy_image": context.envelope["profile_snapshot"]["topology"]["policy_image"],
             "native_observation_sha256": native["observation_sha256"], "expert_seed": native["seed"],
             "actions_sha256": report["forward"]["actions_sha256"], "shape": report["shape"]}
    registry.atomic_json(paths["request"], proof)
    name = invocation.get("name") or "Official RoboTwin Pi0.5 Aloha AgileX"
    model = {"id": model_id, "name": name, "algorithm": registry.ALGORITHM, "model_kind": "vision_language_action",
             "benchmark_id": "robotwin", "training": training_provenance("robotwin"), "status": "READY",
             "execution_profile": registry.PROFILE, "io_profile_id": registry.PROFILE, "model_ready": True,
             "native_control_verified": False, "identity_sha256": identity,
             "manifest_sha256": registry.digest(proof), "weights_sha256": binding["checkpoint_manifest_sha256"]}
    binding_record = {**{k: settings[k] for k in registry.PATH_FIELDS}, "model_id": model_id,
                      "model_name": name, "binding": binding, "identity_sha256": identity}
    inventory = registry.bounded_json(model_root / "installation.json", maximum=4 * 1024**2)
    inputs = [binding_path, model_root / "installation.json", binding["tokenizer_path"], settings["native_python"]]
    inputs += [policy._safe_file(model_root, row["path"]) for row in inventory["files"]]
    return model, binding_record, inputs
