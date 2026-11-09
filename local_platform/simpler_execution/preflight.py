"""Freeze independent Octo/Simulator inputs without loading a model or a GPU."""
import fcntl
import json
from pathlib import Path
import re
import subprocess

from ..evaluation_protocols import digest, get_protocol, inspect_sources
from ..native_input_identity import driver_identity, file_identity, tree_identity
from ..native_runtime_tools import native_tools
from ..robodojo.artifacts import safe_target, verify_file
from ..runtime_identity import runtime_identity
from ..runtime_paths import runtime_python
from ..vla.octo import verify_source
from .contract import PROTOCOL_ID

LOCKS = {
    "simpler": ("config/runtime-specs/simpler/requirements.txt", "config/runtime-specs/simpler/evaluation-requirements.lock"),
    "policy-octo": ("config/runtime-specs/policy-octo/requirements.lock",),
}


def required_packages(project, runtime):
    result = {}
    for name in LOCKS[runtime]:
        for line in (project / name).read_text().splitlines():
            if not line or line.lstrip().startswith(("#", "--")):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([^\s;]+)", line)
            if match is None:
                raise ValueError(f"Unsupported unpinned native dependency in {name}: {line}")
            key = match[1].lower().replace("_", "-")
            if key in result and result[key] != match[2]:
                raise ValueError(f"Conflicting fixed dependency: {key}")
            result[key] = match[2]
    return result


def inspect_interpreter(project, runtime, allowed_sources):
    python = runtime_python(project, runtime)
    environment = python.parent.parent
    value = runtime_identity(python)
    pins = required_packages(project, runtime)
    mismatches = [name for name, version in pins.items() if value["versions"].get(name) != version]
    if value["python"] != str(python) or value["python_version"] != "3.10.12":
        raise ValueError(f"{runtime} 未使用独立的 Python 3.10.12 解释器")
    if mismatches:
        examples = ", ".join(mismatches[:6]) + (" 等" if len(mismatches) > 6 else "")
        raise ValueError(f"{runtime} 独立环境有 {len(mismatches)} 项固定依赖未就绪（{examples}）；请检查对应环境安装后重试")
    modules = ({"simpler_env": allowed_sources[0] / "simpler_env",
                "mani_skill2_real2sim": allowed_sources[1] / "mani_skill2_real2sim"}
               if runtime == "simpler" else {"octo": allowed_sources[0] / "octo"})
    probe = subprocess.run([str(python), "-I", "-c",
        "import importlib.util,json,sys; "
        "specs={name:importlib.util.find_spec(name) for name in json.loads(sys.argv[1])}; "
        "print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,'path':sys.path,"
        "'sources':{name:list(s.submodule_search_locations or []) if s else [] for name,s in specs.items()}}))",
        json.dumps(list(modules))],
        text=True, capture_output=True, check=True, timeout=15)
    paths = json.loads(probe.stdout)
    base = Path(paths["base_prefix"]).resolve(strict=True)
    if (paths["prefix"] != str(environment) or environment.resolve(strict=True) != environment
            or not base.is_relative_to(project / ".runtimes/python")):
        raise ValueError(f"{runtime} must use its independent environment and project Python base")
    for name in paths["path"]:
        path = Path(name).resolve()
        if not any(path.is_relative_to(root) for root in (environment, base, *allowed_sources)):
            raise ValueError(f"{runtime} imports outside its own environment and pinned sources: {path}")
    for name, path in modules.items():
        if paths["sources"].get(name) != [str(path)]:
            raise ValueError(f"{runtime} editable source for {name} differs from its fixed checkout")
    metadata = value.pop("metadata_files")
    if any(not Path(name).resolve(strict=True).is_relative_to(environment) for name in metadata):
        raise ValueError(f"{runtime} metadata refers outside its environment")
    value.update(import_paths=paths, metadata_sha256=digest({name: file_identity(Path(name)) for name in metadata}),
                 venv_config=file_identity(environment / "pyvenv.cfg"))
    return value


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
    cache = safe_target(project, ".cache/huggingface/octo-native")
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
    implementation = ["local_platform/simpler_execution/" + name for name in
                      ("native.py", "worker.py", "results.py", "process.py", "contract.py", "preflight.py", "models.py", "service.py")]
    implementation += ["local_platform/" + name for name in
        ("vla/octo.py", "vla/octo_worker.py", "native_policy_rpc.py", "native_processes.py", "native_rpc_invocation.py", "native_input_identity.py",
         "native_runtime_tools.py", "native_execution_service.py", "runtime_identity.py", "runtime_paths.py", "robodojo/artifacts.py")]
    implementation += ["scripts/lib/runtime_paths.sh", "config/runtime-specs/simpler/source.json",
                       "config/runtime-specs/policy-octo/source.json", *LOCKS["simpler"], *LOCKS["policy-octo"]]
    value = {"schema_version": "simpler-native-preflight.v1", "protocol_id": PROTOCOL_ID,
             "protocol_sha256": protocol["sha256"], "runtimes": runtimes, "sources": sources,
             "models": models, "assets": assets, "native_code": native_code, "tools": native_tools(project, "simpler"),
             "driver": driver_identity(), "bindings": {name: available[name] for name in configurations},
             "implementation": {name: file_identity(project / name) for name in implementation},
             "identity_scope": "Current source, simulator, assets, checkpoint, tokenizer, encoder and execution-file bytes; other dependencies bound by installed metadata. Not a whole-venv or OS byte audit.",
             "native_execution_validated": False, "official_score_available": False}
    return {**value, "sha256": digest(value)}
