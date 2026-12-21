"""Rehearse cuRobo's sparse build inputs offline. Never run setup.py, Torch or a compiler."""

import argparse
import ast
import configparser
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import BadZipFile, ZipFile

if __package__:
    from . import build_capability_image as build
    from .image_materials import MaterialCatalog
else:
    import build_capability_image as build
    from image_materials import MaterialCatalog


ROLE = "bench-robotwin"
CPP = "src/curobo/curobolib/cpp/"


def replay_tag(repo, registration, ref, checksum):
    """Copy an observed lightweight ref into the disposable, tagless checkout only."""
    tag, commit = registration["tag"], registration["revision"]
    if (not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or not re.fullmatch("[a-f0-9]{40}", commit)
            or ref.absolute() != ref.resolve() or not ref.is_file() or ref.stat().st_size > 256):
        raise ValueError("Expected a lightweight cuRobo tag record")
    name = "refs/tags/" + tag
    raw = ref.read_bytes()
    if sha256(raw).hexdigest() != checksum or raw != f"{commit} {name}\n".encode():
        raise ValueError("Captured tag differs from the independent digest or registered cuRobo commit")
    if (not (repo / ".git/shallow").is_file() or build.git(repo, "rev-parse", "HEAD") != commit
            or build.git(repo, "tag", "--list")):
        raise ValueError("Expected the fresh sparse cuRobo checkout")
    # describe --dirty refreshes the index with host inode and time fields even
    # with --no-optional-locks. Check tracked changes without rewriting the build input.
    if build.git(repo, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Expected a clean sparse cuRobo checkout")
    build.git(repo, "update-ref", "--no-deref", name, commit, "0" * 40)
    description = build.git(repo, "describe", "--tags", "--long", "--match", "*[0-9]*")
    prefix = tag + "-0-g"
    if not description.startswith(prefix) or not description[len(prefix):] or not commit.startswith(description[len(prefix):]):
        raise ValueError("Sparse cuRobo checkout does not describe the clean tagged commit")
    return {"ref_sha256": checksum, "git_describe": description, "expected_version": tag[1:],
            "setuptools_scm_executed": False}


def assignment(body, name):
    """Read a single module/function-level assignment without evaluating a package."""
    matches = [stmt.value for stmt in body if isinstance(stmt, (ast.Assign, ast.AnnAssign))
               and any(isinstance(node, ast.Name) and node.id == name
                       for node in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]))]
    if len(matches) != 1:
        raise ValueError("Missing or repeated build declaration: " + name)
    return matches[0]


def extensions(repo):
    statement = assignment(ast.parse((repo / "setup.py").read_bytes()).body, "ext_modules")
    if not isinstance(statement, ast.List):
        raise ValueError("Expected a literal cuRobo extension list")
    modules, units = {}, set()
    for call in statement.elts:
        if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                or call.func.id != "CUDAExtension" or len(call.args) != 2):
            raise ValueError("Unexpected cuRobo extension declaration")
        module, files = map(ast.literal_eval, call.args)
        if (not re.fullmatch(r"curobo\.curobolib\.[a-z_]+_cu", module) or module in modules
                or not isinstance(files, list) or len(set(files)) != len(files)
                or {Path(path).suffix for path in files} != {".cu", ".cpp"}):
            raise ValueError("Invalid cuRobo extension module or sources")
        for path in files:
            if not re.fullmatch(CPP + r"[a-z_]+\.(cu|cpp)", path):
                raise ValueError("Invalid cuRobo compile input path")
            units.add(path)
        modules[module] = files
    if len(modules) != 5:
        raise ValueError("Expected the five pinned cuRobo extensions")
    pending = units.copy()
    checked = set()
    while pending:
        path = pending.pop()
        source = repo / path
        if not source.is_file() or source != source.resolve():
            raise ValueError("Missing or indirect cuRobo compile input: " + path)
        checked.add(path)
        for header in re.findall(r'^\s*#\s*include\s*"([^"]+)"', source.read_text(), re.MULTILINE):
            if not re.fullmatch(r"[a-z_]+\.h", header):
                raise ValueError("Unexpected local cuRobo header")
            if CPP + header not in checked:
                pending.add(CPP + header)
    return {"modules": modules, "headers": sorted(checked - units)}


def requirements(repo, versions, present):
    # Only the candidate review resolves dependency metadata. Standard staging
    # replays the reviewed declarations against the same source and wheel bytes.
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib

    project = tomllib.loads((repo / "pyproject.toml").read_text())
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string((repo / "setup.cfg").read_text())
    if (project["build-system"]["build-backend"] != "setuptools.build_meta"
            or project["tool"]["setuptools_scm"] != {"version_scheme": "no-guess-dev", "local_scheme": "dirty-tag"}
            or cfg["metadata"]["name"] != "nvidia_curobo" or "version" in cfg["metadata"]):
        raise ValueError("Unexpected cuRobo packaging or SCM version scheme")
    backend = project["build-system"]["requires"]
    runtime = cfg["options"]["install_requires"].strip().splitlines()
    names = set()
    for line in [*backend, *runtime]:
        req = Requirement(line.strip())
        name = canonicalize_name(req.name)
        if (req.url or req.extras or req.marker or name not in versions
                or not req.specifier.contains(versions[name], prereleases=True)):
            raise ValueError("cuRobo requirement differs from the target lock: " + name)
        names.add(name)
    return {"backend": backend, "runtime": runtime, "missing_declared_packages": sorted(names - present.keys())}


def architecture_list(value):
    """Reject incomplete or duplicate target requests before opening the large Torch wheel."""
    targets = value.split(";")
    if (any(not re.fullmatch(r"[0-9]+\.[0-9]+a?(?:\+PTX)?", item) for item in targets)
            or len({item.removesuffix("+PTX") for item in targets}) != len(targets)):
        raise ValueError("Specify distinct numeric CUDA targets separated by semicolons")
    return value


def target(version_file, cpp_extension, versions, arch_list):
    """Torch's accepted syntax is only a necessary condition. nvcc and the target GPU remain untested."""
    body = ast.parse(version_file).body
    version = ast.literal_eval(assignment(body, "__version__"))
    cuda = ast.literal_eval(assignment(body, "cuda"))
    if (not re.fullmatch(r"\d+\.\d+", cuda) or version != versions["torch"] + "+cu" + cuda.replace(".", "")
            or not versions["nvidia-cuda-runtime-cu" + cuda.split(".")[0]].startswith(cuda + ".")):
        raise ValueError("Torch wheel and pinned CUDA runtime differ")
    function, = [node for node in ast.parse(cpp_extension).body
                 if isinstance(node, ast.FunctionDef) and node.name == "_get_cuda_arch_flags"]
    supported = ast.literal_eval(assignment(function.body, "supported_arches"))
    architectures = {item.removesuffix("+PTX") for item in architecture_list(arch_list).split(";")}
    if not architectures <= set(supported):
        raise ValueError("Specify distinct numeric CUDA targets accepted by the locked Torch wheel")
    return {"torch": version, "torch_cuda": cuda, "TORCH_CUDA_ARCH_LIST": arch_list, "compiler_checked": False}


def torch_target(store, pin, filename, versions, arch_list):
    from . import check_candidate_wheels as wheels

    if not filename or not wheels.inspect(store, filename, pin, True):
        raise ValueError("A verified target Torch wheel is required for architecture checks")
    return staged_torch_target(store.blob(pin), versions, arch_list)


def staged_torch_target(path, versions, arch_list):
    """Inspect the already hash-checked wheel without loading Torch or a device."""
    with ZipFile(path) as wheel:
        def module(path):
            matches = [entry for entry in wheel.infolist() if entry.filename == path]
            if len(matches) != 1 or not 0 < matches[0].file_size <= 1024**2:
                raise ValueError("Missing, duplicate or oversized Torch declaration: " + path)
            return wheel.read(matches[0])

        return target(module("torch/version.py"), module("torch/utils/cpp_extension.py"), versions, arch_list)


def cuda_inputs(script):
    components = ast.literal_eval(assignment(ast.parse(script).body, "COMPONENTS"))
    if set(components) != {"cuda_nvcc", "cuda_cccl", "cuda_cudart"}:
        raise ValueError("Unexpected CUDA compiler inputs")
    result = {}
    for name, (version, digest) in components.items():
        if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid CUDA build lock")
        result[f"{name}-linux-x86_64-{version}-archive.tar.xz"] = digest
    return result


def review(store, read, reserve, tag_ref, arch_list):
    from . import check_candidate_sources as sources, check_candidate_wheels as wheels
    from . import evaluation_sources, plan_image_updates as updates

    selected = evaluation_sources.selection(read, ROLE)
    source, _ = sources.stage(selected, ROLE, read, store, store.scratch, reserve)
    repo = store.scratch / "sources/robotwin-curobo-source"
    registration = json.loads(read(updates.SPECS + "robotwin/source.json"))["curobo"]
    identity = replay_tag(repo, registration, *tag_ref)
    compile_inputs = extensions(repo)

    def reader(path):
        return read(path.relative_to(build.ROOT).as_posix())

    _, _, versions, pins, *_ = wheels.candidates(ROLE, reader)
    inventory = wheels.check(store, ROLE, read=reader)
    declarations = requirements(repo, versions, inventory["present"])
    components = cuda_inputs(read("scripts/setup/cuda_build.py"))
    settings = torch_target(store, pins["torch"], inventory["present"].get("torch"), versions, arch_list)
    return {"schema": "sim-platform-robotwin-build-inputs.v1", "role": ROLE, "source": source,
            "curobo": {**identity, **compile_inputs, **declarations},
            "target": {**settings, "torch_wheel_sha256": pins["torch"]},
            "cuda_archives_unverified": components, "catalog_sha256": store.checksum,
            "wheel_lock_sha256": inventory["wheel_lock_sha256"], "indexed_distributions": len(inventory["present"]),
            "missing_distributions": sorted(inventory["missing_sha256"]),
            "source_products_unlocked": inventory["source_products_unlocked"],
            "compiled": False, "image_built": False, "native_execution": False, "build_ready": False}


def main(argv=None):
    from . import plan_image_updates as updates

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--tag-ref", nargs=2, required=True, metavar=("FILE", "SHA256"),
                        help="Original output of git show-ref --verify refs/tags/v0.7.8 and its independent digest")
    parser.add_argument("--torch-cuda-arch-list", required=True, type=architecture_list,
                        help="Target compute capabilities, e.g. 8.6;8.9+PTX")
    parser.add_argument("--scratch-root", type=Path)
    parser.add_argument("--min-free-bytes", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, "HEAD")

        @cache
        def read(path):
            data = updates.git(build.ROOT, "cat-file", "blob", commit + ":" + path)
            if data != (build.ROOT / path).read_bytes():
                raise ValueError("Build input differs from the checked commit: " + path)
            return data

        with tempfile.TemporaryDirectory(dir=args.scratch_root) as tmp:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, Path(tmp))
            path, pin = args.tag_ref
            result = review(store, read, args.min_free_bytes, (Path(path), pin), args.torch_cuda_arch_list)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, SyntaxError, configparser.Error,
            BadZipFile, subprocess.SubprocessError) as error:
        parser.error(str(error))
    print(json.dumps(dict(result, source_commit=commit), sort_keys=True, indent=2))
    return int(bool(result["missing_distributions"] or result["source_products_unlocked"]))


if __name__ == "__main__":
    raise SystemExit(main())
