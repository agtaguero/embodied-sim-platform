"""Freeze current RoboDojo inputs; integrity is distinct from native acceptance."""
import hashlib
from pathlib import Path

from ..runtime_identity import runtime_identity
from ..runtime_paths import runtime_python, runtime_source
from .artifacts import verify_installation
from .asset_config import robot_configurations
from .contracts import ASSET_REVISION, digest, integer, read_json, regular_bytes, sealed, task_record
from .layouts import freeze_layout_inventory
from .sources import verify_sources
from .runtime_tools import native_tools


def _sha(path):
    return hashlib.sha256(regular_bytes(path)).hexdigest()


def inspect_runtimes(project):
    """Probe metadata in each isolated interpreter, without loading GPU modules."""
    project = Path(project)
    result = {}
    for name, spec_name, version_field in (("robodojo", "robodojo", "runtime_packages"),
                                           ("policy-robodojo-pi05", "policy-robodojo-pi05", "core_dependencies")):
        spec = read_json(project / "config/runtime-specs" / spec_name / "source.json")
        python = runtime_python(project, name)
        value = runtime_identity(python)
        if (value["python"] != str(python) or not value["python_version"].startswith("3.11.")
                or any(value["versions"].get(package) != version for package, version in spec[version_field].items())):
            raise ValueError(f"Runtime differs from the fixed interpreter/package specification: {name}")
        value["metadata_sha256"] = digest({path: _sha(path) for path in value.pop("metadata_files")})
        value["venv_config_sha256"] = _sha(python.parent.parent / "pyvenv.cfg")
        result[name] = value
    result["robodojo"]["native_tools"] = native_tools(project)
    return result


def _implementation(project):
    names = ["local_platform/robodojo/" + name for name in (
        "__init__.py", "contracts.py", "sources.py", "layouts.py", "artifacts.py", "asset_config.py", "preflight.py", "runtime_tools.py",
        "native.py", "process.py", "results.py", "contract.py", "models.py", "service.py")]
    names += ["local_platform/" + name for name in ("__init__.py", "native_processes.py", "native_execution_service.py", "native_runtime_tools.py", "runtime_paths.py", "runtime_identity.py")]
    names += ["scripts/lib/runtime_paths.sh", "config/runtime-specs/robodojo/source.json",
              "config/runtime-specs/robodojo/tasks.json", "config/runtime-specs/robodojo/asset-source.json",
              "config/runtime-specs/policy-robodojo-pi05/source.json",
              "config/runtime-specs/policy-robodojo-pi05/runtime.py",
              "config/evaluation-protocols/robodojo-simulation42.v1.json"]
    return {name: _sha(project / name) for name in names}


def freeze(project, *, configurations, seed=0, asset_component="assets"):
    """Capture one preflight for multiple tasks sharing a single installation.

    Only the currently pinned seed-0 checkpoint is supported. An incomplete
    asset component is admitted only for its exact stack_bowls/seed-0 scope.
    The caller runs this outside control-plane locks and binds it at commit.
    """
    project = Path(project).resolve(strict=True)
    if (not isinstance(configurations, list) or not 1 <= len(configurations) <= 54
            or any(not isinstance(task, str) for task in configurations)
            or len(set(configurations)) != len(configurations)):
        raise ValueError("Choose one to 54 distinct native task configurations")
    integer(seed, "checkpoint/evaluation seed", 0, 0)
    tasks = [task_record(task) for task in configurations]
    if asset_component not in {"assets", "assets-stack-bowls-seed0"}:
        raise ValueError("Unsupported native asset component")
    if asset_component != "assets" and configurations != ["stack_bowls"]:
        raise ValueError("Minimal asset component only covers stack_bowls seed 0")
    source = runtime_source(project, "robodojo-source")
    source_identity = verify_sources(source)
    policy_spec = read_json(project / "config/runtime-specs/policy-robodojo-pi05/source.json")
    for name, expected in policy_spec["source_revisions"].items():
        if source_identity["revisions"].get(name) != expected:
            raise ValueError("Policy source revision differs from the native bridge")
    for name, expected in policy_spec["files_sha256"].items():
        if _sha(source / name) != expected:
            raise ValueError(f"Fixed policy source bytes differ: {name}")
    runtimes = inspect_runtimes(project)
    tokenizer = project / ".cache/robodojo-pi05/openpi/big_vision/paligemma_tokenizer.model"
    if _sha(tokenizer) != policy_spec["tokenizer"]["sha256"]:
        raise ValueError("Policy tokenizer differs from the fixed specification")
    asset_root = project / ".runtimes/assets/robodojo" / ASSET_REVISION
    if (source / "Assets").resolve(strict=True) != asset_root / "Assets":
        raise ValueError("Native Assets binding differs from the fixed asset revision")
    assets = verify_installation(asset_root, asset_component)
    robot_configs = robot_configurations(asset_root, assets["files"])
    expected_files = {item["path"]: item for item in assets["files"]}
    layouts = {task: freeze_layout_inventory(asset_root / "Assets", task, seed, expected_files=expected_files)
               for task in configurations}
    checkpoint_root = project / ".models/robodojo-pi05-seed0" / ASSET_REVISION
    checkpoint = verify_installation(checkpoint_root, "pi05-seed0")
    artifact_spec = read_json(project / "config/runtime-specs/robodojo/asset-source.json")
    prefix = artifact_spec["components"]["pi05-seed0"]["prefix"]
    if (policy_spec["checkpoint"]["path"] != prefix
            or policy_spec["checkpoint"]["revision"] != checkpoint["revision"]
            or policy_spec["checkpoint"]["repository"] != checkpoint["repository"]):
        raise ValueError("Checkpoint package differs from the policy's fixed training identity")
    checkpoint_path = checkpoint_root / prefix
    if (checkpoint_path / "model.safetensors").exists():
        raise ValueError("A Torch override cannot replace the fixed Orbax checkpoint")
    return sealed({"schema_version": "robodojo-preflight.v1", "project_root": str(project),
                   "source": source_identity, "runtimes": runtimes, "implementation": _implementation(project),
                   "policy_source_sha256": digest(policy_spec), "tokenizer_sha256": policy_spec["tokenizer"]["sha256"],
                   "checkpoint_path": str(checkpoint_path), "checkpoint_sha256": checkpoint["sha256"],
                   "assets_sha256": assets["sha256"], "asset_component": asset_component, "robot_configs": robot_configs,
                   "tasks": tasks, "layouts": layouts, "seed": seed,
                   "native_execution_validated": False, "model_inference_validated": False,
                   "official_score_available": False})
