"""Launch the pinned upstream evaluator; it owns the complete evaluation loop."""
from pathlib import Path
import hashlib
import shlex
import subprocess
from local_platform.native.allocated_entry import entry_argv
import re

from ..runtime_paths import runtime_env, runtime_source
from .contracts import ASSET_REVISION, integer, task_record
from local_platform.native.environment import allowed_environment

# Use the upstream shell's native restart policy and Kit extensions as well as
# main.py. This entrypoint does not edit source or camera implementations.
BOOTSTRAP = '''source "$1"
sim_platform_runtime_environment "$2"
export PYTHONPATH="${1%/scripts/lib/runtime_paths.sh}"
export PATH="$3/bin:$PATH"
export ROBODOJO_RUN_ID="$4" EVAL_NUM="$5"
unset ROBODOJO_USD_ASSET_PREFIX ROBODOJO_MAX_BASH_RETRIES
exec bash "$6" "${@:7}"
'''

POLICY_BOOTSTRAP = '''source "$1"
sim_platform_runtime_environment "$2"
export PYTHONPATH="${1%/scripts/lib/runtime_paths.sh}"
export PATH="$3/bin:$PATH"
exec "$3/bin/python" -u "$4" serve --project-root "$2" "${@:5}"
'''


def policy_invocation(project, checkpoint, *, task, policy_port, seed=0, policy_seed=None, code_root=None):
    """Use the independent policy environment and unchanged official WS server.

    The caller verifies the matched checkpoint inventory before invoking this
    internal command builder. The sampling seed is independent of the training configuration.
    """
    project, checkpoint = Path(project).resolve(), Path(checkpoint).resolve()
    task_record(task)
    integer(seed, "checkpoint/evaluation seed", 0, 2)
    integer(policy_port, "policy port", 1, 65535)
    environment = runtime_env(project, "policy-robodojo-pi05")
    code_root = Path(code_root or project)
    return ["bash", "-c", POLICY_BOOTSTRAP, "robodojo-policy",
            str(code_root / "scripts/lib/runtime_paths.sh"), str(project), str(environment),
            str(code_root / "config/runtime-specs/policy-robodojo-pi05/runtime.py"),
            "--checkpoint", str(checkpoint), "--task", task, "--seed", str(seed),
            "--port", str(policy_port), *(["--policy-seed", str(integer(policy_seed, "policy seed", 0, 2))] if policy_seed is not None else [])]


def invocation(project, output, *, task, seed, run_id, policy_port, episodes=None, data_root=None, code_root=None, serial=False):
    """Build an engine invocation. This does not qualify a model or enqueue work.

    The caller must verify source, assets and policy identity before launch, own
    the local policy process, and supervise the evaluator's whole process group.
    """
    project, output = Path(project).resolve(), Path(output).resolve()
    record = task_record(task)
    integer(seed, "eval seed", 0, 2)
    integer(policy_port, "policy port", 1, 65535)
    if not isinstance(run_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id) is None:
        raise ValueError("Invalid native run identifier")
    if episodes is not None:
        integer(episodes, "custom episodes", 1, record["episodes_per_seed"])
    source = runtime_source(project, "robodojo-source")
    environment = runtime_env(project, "robodojo")
    data_root = Path(data_root if data_root is not None else project / ".local-data").resolve()
    if output == data_root or not output.is_relative_to(data_root):
        raise ValueError("Native output must be a private data root subdirectory")
    assets = project / ".runtimes/assets/robodojo" / ASSET_REVISION / "Assets"
    if (source / "Assets").resolve(strict=True) != assets.resolve(strict=True):
        raise ValueError("Native Assets binding differs from the fixed asset revision")
    code_root = Path(code_root or project)
    command = ["bash", "-c", BOOTSTRAP, "robodojo-native",
               str(code_root / "scripts/lib/runtime_paths.sh"), str(project), str(environment),
               run_id, "native" if episodes is None else str(episodes),
               str(output / "scripts/eval_policy.sh"),
               "--root_dir", str(output), "--task_name", task, "--env_cfg_type", "arx_x5",
               "--device_id", "0", "--policy_name", "Pi_05", "--port", str(policy_port),
               "--host", "127.0.0.1", "--protocol", "ws", "--policy_server_url", f"ws://127.0.0.1:{policy_port}",
               "--additional_info", "sim-platform", "--seed", str(seed)]
    return {**({"serial": True} if serial else {}), "argv": command, "cwd": str(output), "source": str(source),
            "run_id": run_id, "configuration_id": task, "eval_seed": seed,
            "requested_cases": record["episodes_per_seed"] if episodes is None else episodes,
            "native_cases": record["episodes_per_seed"], "native_step_limit": record["native_step_limit"],
            "budget_kind": "native" if episodes is None else "custom",
            "official_score_available": False,
            "result_directory": str(output / "eval_result/RoboDojo" / task / "Pi_05/arx_x5" /
                                    f"{seed}_sim-platform" / run_id)}


def prepare_workspace(spec):
    """Stage the verified shell with explicit lease device binding only."""
    output, source = Path(spec["cwd"]), Path(spec["source"])
    original = source / "scripts/eval_policy.sh"
    content = original.read_bytes()
    expected = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD:scripts/eval_policy.sh"],
                                       text=True, timeout=30, env=allowed_environment()).strip()
    if hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest() != expected:
        raise ValueError("Native evaluation shell differs from its Git pin")
    text = content.decode()
    launch_script = Path(__file__).with_name("action_evidence.py") if spec.get("paired") else "src/eval_client/main.py"
    replacements = {
        'export CUDA_VISIBLE_DEVICES="${device_id}"':
            'export CUDA_VISIBLE_DEVICES="${SIM_PLATFORM_ASSIGNED_GPU:?GPU lease required}"',
        'python -u src/eval_client/main.py':
            shlex.join(entry_argv("python", launch_script, "kit")),
    }
    if spec.get("serial"):
        replacements['--num_envs "$num_envs"'] = "--num_envs 1"
    for before, after in replacements.items():
        if text.count(before) != 1:
            raise ValueError("Native evaluation shell device launch contract changed")
        text = text.replace(before, after)
    output.mkdir(parents=True, exist_ok=False)
    for name in ("Assets", "env_cfg", "src", "XPolicyLab", "env", "task", "utils"):
        (output / name).symlink_to(source / name, target_is_directory=True)
    (output / "scripts").mkdir()
    (output / "scripts/eval_policy.sh").write_text(text)
