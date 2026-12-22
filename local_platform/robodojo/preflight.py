"""Freeze current RoboDojo inputs; integrity is distinct from native acceptance."""
from local_platform.native.source_identity import execution_sources
import hashlib
from pathlib import Path

from local_platform.native.runtime_identity import runtime_identity
from ..runtime_paths import runtime_python, runtime_source
from . import camera_materials, kit
from .artifacts import verify_installation
from .asset_config import robot_configurations
from .contracts import ASSET_REVISION, digest, integer, read_json, regular_bytes, sealed, task_record
from .layouts import freeze_layout_inventory
from .sources import verify_sources
from .runtime_tools import native_tools


def _sha(path):
    return hashlib.sha256(regular_bytes(path)).hexdigest()


def inspect_runtimes(project, *, only=None):
    """Probe metadata in each isolated interpreter, without loading GPU modules."""
    project = Path(project)
    result = {}
    for name, spec_name, version_field in (("robodojo", "robodojo", "runtime_packages"),
                                           ("policy-robodojo-pi05", "policy-robodojo-pi05", "core_dependencies")):
        if only is not None and name != only:
            continue
        spec = read_json(project / "config/runtime-specs" / spec_name / "source.json")
        python = runtime_python(project, name)
        value = runtime_identity(python)
        if (value["python"] != str(python) or not value["python_version"].startswith("3.11.")
                or any(value["versions"].get(package) != version for package, version in spec[version_field].items())):
            raise ValueError(f"Runtime differs from the fixed interpreter/package specification: {name}")
        value["metadata_sha256"] = digest({path: _sha(path) for path in value.pop("metadata_files")})
        value["venv_config_sha256"] = _sha(python.parent.parent / "pyvenv.cfg")
        result[name] = value
    if "robodojo" in result:
        result["robodojo"]["native_tools"] = native_tools(project)
    return result


def implementation_sources():
    """Repository code and fixed inputs bound into the RoboDojo preflight."""
    names = ["local_platform/robodojo/" + name for name in (
        "__init__.py", "contracts.py", "sources.py", "layouts.py", "artifacts.py", "asset_config.py", "preflight.py", "runtime_tools.py",
        "native.py", "process.py", "action_evidence.py", "results.py", "contract.py", "models.py", "service.py")]
    names += ["local_platform/" + name for name in ("__init__.py", "native/processes.py", "native/execution_service.py", "native/runtime_tools.py", "runtime_paths.py", "native/runtime_identity.py")]
    names += ["local_platform/cluster_execution/robodojo_peer.py", "scripts/lib/runtime_paths.sh", "config/runtime-specs/robodojo/source.json",
              "config/runtime-specs/robodojo/tasks.json", "config/runtime-specs/robodojo/asset-source.json",
              "config/runtime-specs/policy-robodojo-pi05/source.json",
              "config/runtime-specs/policy-robodojo-pi05/runtime.py",
              "config/evaluation-protocols/robodojo-simulation42.v1.json", "config/evaluation-protocols/robodojo-simulation42.v2.json"]
    return execution_sources([*names, kit.LOCK, camera_materials.LOCK])


def _implementation(project):
    return {name: _sha(project / name) for name in implementation_sources()}


def inspect_checkpoint(project, seed, artifact_spec, policy_spec, *, verify_bytes=True):
    component = f"pi05-seed{seed}"
    checkpoint_root = project / f".models/robodojo-{component}" / ASSET_REVISION
    checkpoint = verify_installation(checkpoint_root, component, verify_bytes=verify_bytes)
    prefix = artifact_spec["components"][component]["prefix"]
    policy_checkpoint = policy_spec["checkpoints"][str(seed)]
    if (policy_checkpoint["path"] != prefix
            or policy_checkpoint["revision"] != checkpoint["revision"]
            or policy_checkpoint["repository"] != checkpoint["repository"]):
        raise ValueError("Checkpoint package differs from the policy's fixed training identity")
    checkpoint_path = checkpoint_root / prefix
    if (checkpoint_path / "model.safetensors").exists():
        raise ValueError("A Torch override cannot replace the fixed Orbax checkpoint")
    return {"model_id": f"robodojo-{component}", "path": str(checkpoint_path),
            "sha256": checkpoint["sha256"], "train_config_name": policy_checkpoint["train_config_name"]}


def freeze(project, *, configurations, seeds=(0,), asset_component="assets", model_id=None, code_root=None, peer=None, verify_bytes=True):
    """Capture one preflight for multiple tasks sharing a single installation.

    Shared assets and runtimes are verified once; every requested seed binds
    its own checkpoint and layouts. The minimal asset component is seed-0 only.
    The caller runs this outside control-plane locks and binds it at commit.
    """
    project = Path(project).resolve(strict=True)
    code_root = Path(code_root or project)
    if model_id is not None and model_id not in {f"robodojo-pi05-seed{i}" for i in range(3)}:
        raise ValueError("Unknown RoboDojo checkpoint")
    if (not isinstance(configurations, list) or not 1 <= len(configurations) <= 54
            or any(not isinstance(task, str) for task in configurations)
            or len(set(configurations)) != len(configurations)):
        raise ValueError("Choose one to 54 distinct native task configurations")
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Choose distinct checkpoint/evaluation seeds")
    for seed in seeds:
        integer(seed, "checkpoint/evaluation seed", 0, 2)
    seeds = sorted(seeds)
    tasks = [task_record(task) for task in configurations]
    if asset_component not in {"assets", "assets-stack-bowls-seed0"}:
        raise ValueError("Unsupported native asset component")
    if asset_component != "assets" and (configurations != ["stack_bowls"] or seeds != [0]):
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
    extensions = kit.verify_extensions(project, code_root) if peer is not None else None
    materials = camera_materials.verify(project, code_root) if peer is not None else None
    remote = peer.rpc.call("inspect", model_id) if peer is not None else None
    if remote is None:
        runtimes = inspect_runtimes(project)
        tokenizer = project / ".models/robodojo-pi05-tokenizer/openpi/big_vision/paligemma_tokenizer.model"
        tokenizer_sha = _sha(tokenizer)
    else:
        runtimes = {**inspect_runtimes(project, only="robodojo"), **remote["runtimes"]}
        tokenizer_sha = remote["tokenizer_sha256"]
    if tokenizer_sha != policy_spec["tokenizer"]["sha256"]:
        raise ValueError("Policy tokenizer differs from the fixed specification")
    asset_root = project / ".runtimes/assets/robodojo" / ASSET_REVISION
    if (source / "Assets").resolve(strict=True) != asset_root / "Assets":
        raise ValueError("Native Assets binding differs from the fixed asset revision")
    assets = verify_installation(asset_root, asset_component, verify_bytes=verify_bytes)
    robot_configs = robot_configurations(asset_root, assets["files"])
    expected_files = {item["path"]: item for item in assets["files"]}
    if materials and expected_files.get(camera_materials.STAND, {}).get("sha256") != materials["object_sha256"]:
        raise ValueError("Camera material lock differs from native stand")
    layouts = {str(seed): {task: freeze_layout_inventory(
        asset_root / "Assets", task, seed, expected_files=expected_files) for task in configurations}
        for seed in seeds}
    artifact_spec = read_json(project / "config/runtime-specs/robodojo/asset-source.json")
    checkpoints = {}
    training_seeds = seeds if model_id is None else [int(model_id[-1])]
    for seed in training_seeds:
        if remote is None:
            checkpoints[str(seed)] = inspect_checkpoint(project, seed, artifact_spec, policy_spec, verify_bytes=verify_bytes)
        else:
            checkpoints[str(seed)] = remote["checkpoint"]
            if checkpoints[str(seed)]["model_id"] != model_id:
                raise ValueError("Policy image inspected a different training checkpoint")
    if model_id is not None:
        selected = checkpoints[str(training_seeds[0])]
        checkpoints = {str(seed): selected for seed in seeds}
    return sealed({**({"model_id": model_id} if model_id is not None else {}), "schema_version": "robodojo-preflight.v2", "project_root": str(project),
                   **({"kit": extensions, "camera_materials": materials} if extensions is not None else {}),
                   "source": source_identity, "runtimes": runtimes, "implementation": _implementation(code_root),
                   "policy_source_sha256": digest(policy_spec), "tokenizer_sha256": policy_spec["tokenizer"]["sha256"],
                   "checkpoints": checkpoints, "checkpoint_sha256": digest(checkpoints),
                   "assets_sha256": assets["sha256"], "asset_component": asset_component, "robot_configs": robot_configs,
                   "tasks": tasks, "layouts": layouts, "seeds": seeds,
                   "native_execution_validated": False, "model_inference_validated": False,
                   "official_score_available": False})
