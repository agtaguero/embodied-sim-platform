"""Qualify the unchanged OpenPI adapter on an observation from its allocated RoboTwin companion."""
import hashlib
import json
from pathlib import Path
import subprocess

from local_platform.benchmarks.context import training_provenance
from local_platform.cluster_execution.pod import child_environment
from local_platform.native.supervised_process import SupervisedProcess
from . import model_registry as registry
from . import policy


def qualify(invocation, context, settings):
    model_id = invocation["model_id"]
    folder = context.output / "qualification" / "models" / model_id
    folder.mkdir(parents=True)
    paths = {k: folder / ("robotwin-" + k + ".json") for k in ("observation", "native", "forward", "request")}
    binding_path = Path(settings["binding_path"])
    binding = registry.bounded_json(binding_path, maximum=4 * 1024**2)
    identity = policy.binding_identity(binding)
    args = [settings["native_python"], "-m", "local_platform.robotwin_execution.model_registry", "capture",
            "--source", settings["native_source"], "--output", str(paths["observation"]), "--report", str(paths["native"]),
            "--parent-pid", "supervisor"]
    context.report({"phase": "native_observation", "model_id": model_id})
    with (folder / "native.log").open("xb") as log:
        process = SupervisedProcess(
            args, receipt_path=folder / "capture-cleanup.json", cwd=context.runtime_root,
            env=child_environment(context.environment), stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, parent_pid_env=policy.QUALIFICATION_PARENT_ENV,
        )
        try:
            while True:
                context.check()
                try:
                    returncode = process.wait(timeout=.5)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if returncode:
                raise RuntimeError("RoboTwin native qualification capture failed")
        finally:
            process.stop_and_reap()
    observation = registry.bounded_json(paths["observation"], maximum=16 * 1024**2)
    native = registry.bounded_json(paths["native"], maximum=4 * 1024**2)
    if (native["real_native_observation"] is not True or native["expert_valid"] is not True
            or native["cleanup_complete"] is not True or native["task_id"] != "stack_blocks_two"
            or native["difficulty"] != "easy" or native["seed"] not in range(100000, 100003)
            or native["identity"]["source_path"] != settings["native_source"]
            or native["observation_sha256"] != observation["observation_sha256"]
            or native["observation_file_sha256"] != hashlib.sha256(paths["observation"].read_bytes()).hexdigest()):
        raise ValueError("RoboTwin qualification requires a matching expert-admitted bilateral observation")
    context.report({"phase": "checkpoint_forward", "model_id": model_id})
    report = context.simulator.rpc.call("qualify", observation)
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
    model_root = Path(context.model_mount["mount_root"])
    inventory = json.loads((model_root / "installation.json").read_bytes())
    inputs = [binding_path, model_root / "installation.json", binding["tokenizer_path"], settings["native_python"]]
    inputs += [model_root / row["path"] for row in inventory["files"]]
    return model, binding_record, inputs
