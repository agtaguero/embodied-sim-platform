"""Freeze native input bytes outside queue locks, without initializing a GPU."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from ..evaluation_protocols import digest, get_protocol, inspect_sources
from ..runtime_identity import runtime_identity
from ..runtime_paths import runtime_python, runtime_source
from .contract import PROTOCOL_IDS
from .native import CATALOG, verified_bytes


def _stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def file_identity(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Native identity requires a regular file: {path}")
    before = path.stat()
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError(f"Native input was replaced before reading: {path}")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError(f"Native input changed while being read: {path}")
    if _stamp(before) != _stamp(path.stat()):
        raise ValueError(f"Native input changed while being frozen: {path}")
    return {"size_bytes": before.st_size, "sha256": checksum.hexdigest()}


def tree_identity(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"Missing independent native input tree: {root}")
    entries = {}
    for base, directories, files in os.walk(root, followlinks=False):
        directories[:] = sorted(name for name in directories if name != "__pycache__")
        for name in directories:
            if (Path(base) / name).is_symlink():
                raise ValueError(f"Unbound native directory link: {Path(base) / name}")
        for name in sorted(files):
            path = Path(base) / name
            if name.endswith((".pyc", ".pyo")):
                continue
            entries[str(path.relative_to(root))] = file_identity(path)
            if len(entries) > 10_000:
                raise ValueError("Native input tree exceeds the explicit preflight file budget")
    if not entries:
        raise ValueError(f"Empty native input tree: {root}")
    return {"root": str(root), "files": len(entries), "size_bytes": sum(v["size_bytes"] for v in entries.values()),
            "sha256": digest(entries)}


def inspect_interpreter(project, specification):
    python = runtime_python(project, "maniskill")
    environment = python.parent.parent
    value = runtime_identity(python)
    if (value["python"] != str(python) or value["python_version"] != specification["python_version"]
            or any(value["versions"].get(k) != v for k, v in specification["packages"].items())):
        raise ValueError("ManiSkill interpreter or fixed native evaluation dependencies differ")
    probe = subprocess.run([str(python), "-I", "-c",
        "import json,sys;print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,'path':sys.path}))"],
        text=True, capture_output=True, check=True, timeout=15)
    paths = json.loads(probe.stdout)
    base = Path(paths["base_prefix"]).resolve(strict=True)
    if paths["prefix"] != str(environment) or not base.is_relative_to(project / ".runtimes/python"):
        raise ValueError("ManiSkill must use its independent environment and project Python base")
    for name in paths["path"]:
        path = Path(name).resolve()
        if not (path.is_relative_to(environment) or path.is_relative_to(base)):
            raise ValueError(f"ManiSkill imports outside its independent environment: {path}")
    metadata = value.pop("metadata_files")
    if any(not Path(path).resolve(strict=True).is_relative_to(environment) for path in metadata):
        raise ValueError("ManiSkill distribution metadata refers to another environment")
    value.update(import_paths=paths, metadata_sha256=digest({path: file_identity(path) for path in metadata}),
                 venv_config=file_identity(environment / "pyvenv.cfg"))
    return value


def driver_identity():
    path = Path("/proc/driver/nvidia/version")
    with path.open("rb") as stream:
        value = stream.read(16 * 1024 + 1)
    if len(value) > 16 * 1024 or not value.startswith(b"NVRM version:"):
        raise ValueError("Unable to identify the loaded NVIDIA driver")
    return {"loaded_version": value.decode("utf-8").strip(), "sha256": hashlib.sha256(value).hexdigest()}


def freeze(project, *, protocol_id, configurations):
    project = Path(project).resolve(strict=True)
    if protocol_id not in PROTOCOL_IDS:
        raise ValueError("Unsupported native ManiSkill protocol")
    if (not isinstance(configurations, list) or not configurations or len(configurations) > 26
            or any(not isinstance(c, str) for c in configurations) or len(set(configurations)) != len(configurations)):
        raise ValueError("Select one to 26 distinct fixed checkpoint bindings")
    protocol = get_protocol(protocol_id)
    allowed = {row["id"] for row in protocol["configurations"]}
    if set(configurations) - allowed:
        raise ValueError("Checkpoint selection is outside the fixed protocol")
    catalog = json.loads((project / CATALOG).read_text())
    specification_path = project / "config/runtime-specs/maniskill/native-evaluation.json"
    specification = json.loads(specification_path.read_text())
    runtime = inspect_interpreter(project, specification)
    site = runtime_python(project, "maniskill").parent.parent / "lib/python3.12/site-packages"
    sources = inspect_sources(protocol_id, {"platform": project, "maniskill": site,
        "maniskill_ppo": runtime_source(project, "maniskill-ppo-source") / "v3.0.1"}, include_task_files=True)
    if not sources["all_listed_files_match"]:
        mismatches = [row["path"] for row in sources["files"] if row["status"] != "matched"]
        raise ValueError("Fixed native protocol source differs: " + ", ".join(mismatches[:5]))
    native_packages = {name: tree_identity(site / name) for name in specification["native_package_trees"]}
    verified_bytes(project, catalog["physx_library"])
    tasks = {row["id"]: row for row in json.loads((project / "config/runtime-specs/maniskill/tasks.json").read_text())["tasks"]}
    bindings = {row["id"]: row for row in catalog["checkpoints"]}
    assets, selected = {}, {}
    for identifier in configurations:
        binding = bindings[identifier]
        verified_bytes(project, binding["checkpoint"])
        verified_bytes(project, binding["metadata"])
        task = tasks[binding["task_id"]]
        required = list(task["task_assets"])
        for robot in binding["robot_ids"]:
            required.extend(task["robot_assets"][robot])
        for item in required:
            path = project / ".runtimes/assets/maniskill" / item["path"]
            if not path.resolve(strict=True).is_relative_to(project / ".runtimes/assets/maniskill"):
                raise ValueError("Robot asset leaves the canonical asset installation")
            if path.with_name(path.name + ".sim-platform-incomplete").exists() or (path / ".sim-platform-incomplete").exists():
                raise ValueError(f"Native asset installation is incomplete: {path}")
            if item["path"] not in assets:
                assets[item["path"]] = tree_identity(path)
        selected[identifier] = binding
    implementation_names = ["local_platform/maniskill_execution/" + name for name in
                            ("__init__.py", "native.py", "results.py", "contract.py", "preflight.py", "process.py", "models.py", "service.py")]
    implementation_names += ["local_platform/runtime_identity.py", "local_platform/runtime_paths.py",
                             "local_platform/native_processes.py", "local_platform/native_execution_service.py", "scripts/lib/runtime_paths.sh",
                             CATALOG, "config/runtime-specs/maniskill/tasks.json",
                             "config/runtime-specs/maniskill/native-evaluation.json"]
    value = {"schema_version": "maniskill-native-preflight.v1", "protocol_id": protocol_id,
             "protocol_sha256": protocol["sha256"], "runtime": runtime, "sources": sources,
             "driver": driver_identity(),
             "native_packages": native_packages, "external_assets": assets, "bindings": selected,
             "physx_library": catalog["physx_library"], "identity_scope": specification["identity_scope"],
             "implementation": {name: file_identity(project / name) for name in implementation_names},
             "native_execution_validated": False, "official_score_available": False}
    return {**value, "sha256": digest(value)}
