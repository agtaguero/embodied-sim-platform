"""Bounded installed-runtime metadata without simulator or model imports."""
import hashlib
import json
from pathlib import Path
import subprocess
import re

from packaging.version import Version
from local_platform.native.environment import allowed_environment


def runtime_identity(python):
    # Metadata only, in isolated Python: do not import jax/torch/SAPIEN here.
    code = ("import importlib.metadata as m,json,sys,pathlib; "
            "ds=list(m.distributions()); "
            "print(json.dumps({'python':sys.executable,'python_version':sys.version.split()[0],"
            "'versions':{d.metadata['Name'].lower().replace('_','-'):d.version for d in ds},"
            "'metadata_files':sorted({str(pathlib.Path(d._path)/n) for d in ds "
            "for n in ('METADATA','RECORD','direct_url.json') if (pathlib.Path(d._path)/n).is_file()})}))")
    result = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True,
                            timeout=30, check=True, env=allowed_environment())
    if len(result.stdout) > 2 * 1024**2:
        raise ValueError("Runtime metadata exceeds qualification budget")
    value = json.loads(result.stdout)
    executable_hash = hashlib.sha256()
    with Path(value["python"]).resolve().open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            executable_hash.update(block)
    value["executable_sha256"] = executable_hash.hexdigest()
    return value


def inspect_environment(project, runtime, *, allowed_sources=(), modules=None, pins=None, python_version='3.10.12'):
    """Bind isolated import paths and installed metadata without loading engines."""
    from local_platform.evaluation_protocols import digest
    from local_platform.native.input_identity import file_identity
    from local_platform.runtime_paths import runtime_python
    modules, pins = modules or {}, pins or {}
    python = runtime_python(project, runtime)
    environment = python.parent.parent
    value = runtime_identity(python)
    mismatches = [name for name, version in pins.items() if name not in value['versions']
                  or Version(value['versions'][name]) != Version(version)]
    if value["python"] != str(python) or value["python_version"] != python_version:
        raise ValueError(f"{runtime} 未使用独立的 Python {python_version} 解释器")
    if mismatches:
        examples = ", ".join(mismatches[:6]) + (" 等" if len(mismatches) > 6 else "")
        raise ValueError(f"{runtime} 独立环境有 {len(mismatches)} 项固定依赖未就绪（{examples}）；请检查对应环境安装后重试")
    probe = subprocess.run([str(python), "-I", "-c",
        "import importlib.util,json,sys; "
        "specs={name:importlib.util.find_spec(name) for name in json.loads(sys.argv[1])}; "
        "print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,'path':sys.path,"
        "'sources':{name:list(s.submodule_search_locations or []) if s else [] for name,s in specs.items()}}))",
        json.dumps(list(modules))],
        text=True, capture_output=True, check=True, timeout=15, env=allowed_environment())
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


def pinned_packages(files):
    """Read strict package pins from repository-owned requirement files."""
    result = {}
    for name in files:
        for line in Path(name).read_text().splitlines():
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
