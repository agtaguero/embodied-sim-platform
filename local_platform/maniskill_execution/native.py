"""Prepare inputs for the unchanged ManiSkill v3.0.1 PPO evaluation script.

The original evaluator owns resets, RNG, controllers, termination and metrics.
This module does not execute, schedule, qualify a model or calculate success.
"""
import hashlib
import json
import os
from pathlib import Path

from local_platform.native.model_mount import frozen_model_root
from ..runtime_paths import runtime_env
from local_platform.native.allocated_entry import entry_argv

CATALOG = "config/runtime-specs/maniskill/ppo-checkpoints.json"
BOOTSTRAP = '''set -euo pipefail
source "$1"
sim_platform_runtime_environment "$2"
export HOME="$3/home" XDG_CONFIG_HOME="$3/home/.config" XDG_DATA_HOME="$3/home/.local/share"
if [[ -v SIM_PLATFORM_FROZEN_MODEL_ROOT ]]; then
    export MS_ASSET_DIR="${SIM_PLATFORM_FROZEN_MODEL_ROOT:?Frozen model mount is empty}/assets/maniskill"
else
    export MS_ASSET_DIR="$2/.runtimes/assets/maniskill"
fi
export PATH="$4/bin:$PATH"
export PYTHONPATH="$5"
shift 5
exec "$@"
'''


def catalog_binding(root, checkpoint_id):
    catalog = json.loads((root / CATALOG).read_bytes())
    for row in catalog["checkpoints"]:
        if row["id"] == checkpoint_id:
            return row, catalog["native_evaluator"]
    raise ValueError("Unknown registered ManiSkill PPO checkpoint")


def runtime_root(project):
    """Resolve the deployment-owned installation independently of checked-out code."""
    configured = os.environ.get("SIM_PLATFORM_RUNTIME_ROOT")
    if configured is not None and not configured.strip():
        raise ValueError("SIM_PLATFORM_RUNTIME_ROOT must name an installation directory")
    root = Path(configured if configured is not None else project).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("SIM_PLATFORM_RUNTIME_ROOT must name an installation directory")
    return root


def _integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
    return value


def asset_root(installation):
    mount = frozen_model_root()
    return (mount / "assets" if mount else installation / ".runtimes/assets") / "maniskill"


def verified_bytes(project, item):
    relative = Path(item["path"])
    root = project
    mount = frozen_model_root()
    if mount and relative.is_relative_to(".models/maniskill-ppo"):
        root, relative = mount / "checkpoints", relative.relative_to(".models")
    elif mount and relative.is_relative_to(".runtimes/assets/maniskill"):
        root, relative = mount / "assets", relative.relative_to(".runtimes/assets")
    path = root / relative
    if (not path.is_relative_to(root) or path.resolve(strict=True) != path
            or not path.is_file()):
        raise ValueError(f"Native input must be a regular project file: {path}")
    body = path.read_bytes()
    if (hashlib.sha256(body).hexdigest() != item["sha256"]
            or "size_bytes" in item and len(body) != item["size_bytes"]):
        raise ValueError(f"Native input differs from its fixed identity: {path}")
    return body


def invocation(project, output, *, checkpoint_id, episodes=20, seed=1, data_root=None, paired_channel=None, wall_seconds=None):
    """Build one continuous native rollout, with no per-episode reset shim.

    A caller must still verify runtime/assets, acquire capacity and supervise the
    child process tree. In particular, this command builder is not a preflight.
    """
    project = Path(project).resolve(strict=True)
    installation = runtime_root(project)
    output = Path(output).resolve()
    data_root = Path(data_root if data_root is not None else project / ".local-data").resolve()
    if output == data_root or not output.is_relative_to(data_root):
        raise ValueError("Native output must be a private data root subdirectory")
    _integer(episodes, "episodes", 1, 1000)
    _integer(seed, "seed", 0, 2**31 - 1)
    catalog_bytes = (project / CATALOG).read_bytes()
    catalog = json.loads(catalog_bytes)
    binding = next((entry for entry in catalog["checkpoints"] if entry["id"] == checkpoint_id), None)
    if binding is None:
        raise ValueError("Unknown fixed ManiSkill checkpoint binding")
    source = catalog["native_evaluator"]
    runtime = runtime_env(installation, "maniskill")
    steps = episodes * binding["max_episode_steps"]
    entry = entry_argv(runtime / "bin/python", installation / source["path"], "sapien")
    if paired_channel:
        entry = [str(runtime / "bin/python"), "-u", "-m", "local_platform.maniskill_execution.paired_evaluator",
                 checkpoint_id, paired_channel, str(wall_seconds)]
    command = ["bash", "-c", BOOTSTRAP, "maniskill-native",
               str(project / "scripts/lib/runtime_paths.sh"), str(installation), str(output),
               str(runtime), str(project), *entry,
               "--evaluate", "--env-id", binding["task_id"],
               "--control-mode", binding["control_mode"], "--checkpoint", str(output / "checkpoint.pt"),
               "--num-eval-envs", "1", "--num-eval-steps", str(steps), "--seed", str(seed)]
    example = catalog["official_example"]
    matches_example = (binding["task_id"] == example["task_id"]
                       and binding["control_mode"] == example["control_mode"]
                       and steps == example["num_eval_steps"] and seed == example["seed"])
    return {**({"paired": True} if paired_channel else {}), "argv": command, "cwd": str(output), "project": str(project), "runtime_root": str(installation),
            "catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(), "binding": binding,
            "source": source, "physx_library": catalog["physx_library"],
            "eval_seed": seed, "requested_cases": episodes,
            "num_eval_steps": steps, "matches_readme_example": matches_example,
            "official_score_available": False, "native_execution_validated": False,
            "result_directory": str(output / "test_videos")}


def prepare_workspace(spec):
    """Stage a tiny checkpoint copy so native recording cannot write into models.

    SAPIEN's unmodified public loader reads ~/.sapien/physx. Bind its private
    home to the existing asset installation; no source patch or automatic fetch.
    """
    project, output = Path(spec["project"]), Path(spec["cwd"])
    installation = runtime_root(project)
    if str(installation) != spec["runtime_root"]:
        raise ValueError("Native runtime installation changed after command construction")
    if hashlib.sha256((project / CATALOG).read_bytes()).hexdigest() != spec["catalog_sha256"]:
        raise ValueError("ManiSkill catalog changed after command construction")
    verified_bytes(installation, spec["source"])
    verified_bytes(installation, spec["binding"]["metadata"])
    checkpoint = verified_bytes(installation, spec["binding"]["checkpoint"])
    verified_bytes(installation, spec["physx_library"])
    physx = asset_root(installation) / "physx"
    output.mkdir(parents=True, exist_ok=False)
    if not spec.get("paired"):
        (output / "checkpoint.pt").write_bytes(checkpoint)
    (output / "home/.sapien").mkdir(parents=True)
    (output / "home/.sapien/physx").symlink_to(physx, target_is_directory=True)
