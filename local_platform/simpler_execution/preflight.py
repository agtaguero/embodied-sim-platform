"""Freeze independent Octo/Simulator inputs without loading a model or a GPU."""
from local_platform.native.source_identity import execution_sources
import fcntl
import json
from pathlib import Path
import subprocess

from ..evaluation_protocols import digest, get_protocol, inspect_sources
from local_platform.native.input_identity import driver_identity, file_identity, tree_identity
from local_platform.native.runtime_tools import native_tools
from local_platform.native.artifacts import safe_target, verify_file
from local_platform.native.runtime_identity import inspect_environment, pinned_packages
from ..vla.octo import verify_source
from .contract import PROTOCOL_ID

LOCKS = {
    "simpler": ("config/runtime-specs/simpler/requirements.txt", "config/runtime-specs/simpler/evaluation-requirements.lock"),
    "policy-octo": ("config/runtime-specs/policy-octo/requirements.lock",),
}


def implementation_sources():
    """Repository code and fixed inputs bound into the Simpler preflight."""
    names = ["local_platform/simpler_execution/" + name for name in
             ("native.py", "worker.py", "results.py", "process.py", "contract.py", "preflight.py", "models.py", "service.py")]
    names += ["local_platform/" + name for name in
        ("vla/octo.py", "vla/octo_worker.py", "native/policy_rpc.py", "native/processes.py", "native/rpc_invocation.py", "native/input_identity.py",
         "native/runtime_tools.py", "native/execution_service.py", "native/runtime_identity.py", "runtime_paths.py", "native/artifacts.py")]
    names += ["scripts/lib/runtime_paths.sh", "config/runtime-specs/simpler/source.json",
              "config/runtime-specs/policy-octo/source.json", *LOCKS["simpler"], *LOCKS["policy-octo"]]
    return execution_sources(names)


def required_packages(project, runtime):
    return pinned_packages(project / name for name in LOCKS[runtime])


def inspect_interpreter(project, runtime, allowed_sources):
    modules = ({"simpler_env": allowed_sources[0] / "simpler_env",
                "mani_skill2_real2sim": allowed_sources[1] / "mani_skill2_real2sim"}
               if runtime == "simpler" else {"octo": allowed_sources[0] / "octo"})
    return inspect_environment(project, runtime, allowed_sources=allowed_sources, modules=modules,
                               pins=required_packages(project, runtime))


def model_inputs(project, specification, checkpoint_ids):
    selected = {}
    for item in specification["checkpoints"]:
        if item["id"] not in checkpoint_ids:
            continue
        root = safe_target(project, f".models/octo/{item['id']}/{item['revision']}")
        with safe_target(root, ".install.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            files = []
            for record in item["files"]:
                expected = dict(record)
                if "sha256" in expected:
                    expected["lfs_sha256"] = expected.pop("sha256")
                files.append(verify_file(safe_target(root, record["path"]), expected))
            selected[item["id"]] = {"root": str(root), "revision": item["revision"], "files": files}
    if set(selected) != set(checkpoint_ids):
        raise ValueError("Checkpoint is outside the fixed Octo catalog")
    tokenizer = specification["tokenizer"]
    cache = safe_target(project, ".models/octo/tokenizer-runtime")
    with safe_target(cache, ".install.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if safe_target(cache, "models--t5-base/refs/main").read_text() != tokenizer["revision"]:
            raise ValueError("Private tokenizer cache revision differs")
        snapshot = safe_target(cache, f"models--t5-base/snapshots/{tokenizer['revision']}")
        files = [verify_file(safe_target(snapshot, item["path"]), item) for item in tokenizer["files"]]
    return {"checkpoints": selected, "tokenizer": {"root": str(snapshot), "revision": tokenizer["revision"], "files": files}}


def freeze(project, *, configurations):
    project = Path(project).resolve(strict=True)
    protocol = get_protocol(PROTOCOL_ID)
    available = {row["id"]: row for row in protocol["configurations"]}
    if (not configurations or len(set(configurations)) != len(configurations)
            or set(configurations) - set(available)):
        raise ValueError("Select distinct fixed Octo Bridge configurations")
    source = safe_target(project, ".runtimes/sources/simpler-source")
    native = safe_target(source, "ManiSkill2_real2sim")
    simpler_spec = json.loads((project / "config/runtime-specs/simpler/source.json").read_text())
    octo_spec = json.loads((project / "config/runtime-specs/policy-octo/source.json").read_text())
    octo = safe_target(project, octo_spec["source_directory"])
    for path, revision in ((source, simpler_spec["revision"]), (native, simpler_spec["native_revision"]), (octo, octo_spec["revision"])):
        verify_source(path, revision)
    sources = inspect_sources(PROTOCOL_ID, {"simpler": source, "simpler_native": native, "octo": octo}, include_task_files=True)
    if not sources["all_listed_files_match"]:
        raise ValueError("Fixed native protocol sources differ")
    runtimes = {"simpler": inspect_interpreter(project, "simpler", (source, native)),
                "policy-octo": inspect_interpreter(project, "policy-octo", (octo,))}
    models = model_inputs(project, octo_spec, {available[c]["checkpoint_id"] for c in configurations})
    assets = {str(path.relative_to(project)): tree_identity(path) for path in
              (native / "data", native / "mani_skill2_real2sim/assets/descriptions/widowx_description")}
    native_code = {str(path.relative_to(project)): tree_identity(path) for path in
                   (source / "simpler_env", native / "mani_skill2_real2sim/agents",
                    native / "mani_skill2_real2sim/envs", native / "mani_skill2_real2sim/utils", octo / "octo",
                    project / ".runtimes/envs/simpler/lib/python3.10/site-packages/sapien")}
    implementation = implementation_sources()
    value = {"schema_version": "simpler-native-preflight.v1", "protocol_id": PROTOCOL_ID,
             "protocol_sha256": protocol["sha256"], "runtimes": runtimes, "sources": sources,
             "models": models, "assets": assets, "native_code": native_code, "tools": native_tools(project, "simpler"),
             "driver": driver_identity(), "bindings": {name: available[name] for name in configurations},
             "implementation": {name: file_identity(project / name) for name in implementation},
             "identity_scope": "Current source, simulator, assets, checkpoint, tokenizer, encoder and execution-file bytes; other dependencies bound by installed metadata. Not a whole-venv or OS byte audit.",
             "native_execution_validated": False, "official_score_available": False}
    return {**value, "sha256": digest(value)}
