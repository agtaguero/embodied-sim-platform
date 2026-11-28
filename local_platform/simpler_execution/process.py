"""Own one native evaluator and one independent, continuous policy stream."""
import hashlib
import json
from pathlib import Path

from local_platform.native.rpc_invocation import execute as supervise
from .results import collect, grid_cases


def prepare_workspace(spec, socket_path):
    output = Path(spec["cwd"])
    output.mkdir(parents=True, exist_ok=False)
    config = spec["configuration"]
    project = Path(spec["project"])
    root = Path(spec.get("runtime_root", project))
    if "policy" in spec:
        policy_config = spec["policy"]
        module = "local_platform.simpler_execution.policy_worker"
        runtime = spec["policy_runtime"]
    else:
        module = "local_platform.vla.octo_worker"
        runtime = "policy-octo"
        policy_config = {"schema": "simpler-octo-worker.v1", "checkpoint_id": config["checkpoint_id"],
                     "init_rng": config["init_rng"], "policy_setup": "widowx_bridge"}
    identities = {}
    for name, value in (("native", config), ("policy", policy_config)):
        payload = json.dumps(value, sort_keys=True, allow_nan=False).encode()
        (output / f"{name}-config.json").write_bytes(payload)
        identities[name] = hashlib.sha256(payload).hexdigest()
    policy = [str(root / ".runtimes/envs" / runtime / "bin/python"), "-u", "-m", module,
              "--config", str(output / "policy-config.json"), "--identity", identities["policy"],
              "--socket", str(socket_path), "--ready", str(output / "policy-ready.json")]
    native = [str(root / ".runtimes/envs/simpler/bin/python"), "-u", "-m", "local_platform.simpler_execution.worker",
              "--config", str(output / "native-config.json"), "--identity", identities["native"],
              "--socket", str(socket_path), "--policy-identity", identities["policy"], "--output", str(output)]
    return {**spec, "native_identity": identities["native"], "policy_identity": identities["policy"], "policy_argv": policy, "argv": native}


def execute(spec, **options):
    result = supervise(spec, prepare_workspace=prepare_workspace, collect=collect, **options)
    if "policy" in spec and result["status"] == "cancelled":
        cases = grid_cases(spec)
        result.update(cases=cases, completed_cases=len(cases))
    return result
