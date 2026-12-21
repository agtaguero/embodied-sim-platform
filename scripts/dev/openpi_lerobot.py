"""Review the exact Git dependency shared by both OpenPI workspaces without invoking Poetry."""

from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

if __package__:
    from . import build_capability_image as build, plan_image_updates as updates
    from .openpi_workspace import ENV
else:
    import build_capability_image as build
    import plan_image_updates as updates
    from openpi_workspace import ENV


GIT = "https://github.com/huggingface/lerobot"
CHECKOUT = "lerobot-source"
PATHS = ("LICENSE", "README.md", "lerobot", "pyproject.toml")
LOCK = build.ROOT / updates.OPENPI_LEROBOT


def contract(read, revision):
    pin = json.loads(read(LOCK))
    if (pin["schema"] != "sim-platform-openpi-lerobot-source.v1" or pin["repository"] != GIT
            or not re.fullmatch("[0-9a-f]{40}", revision) or pin["revision"] != revision
            or not re.fullmatch("[0-9a-f]{40}", pin["root_tree"])
            or not re.fullmatch("[0-9a-f]{64}", pin["content_sha256"])
            or any(type(pin[k]) is not int or pin[k] <= 0 for k in ("bytes", "file_count"))):
        raise ValueError("Invalid OpenPI LeRobot source lock")
    return pin


def stage(repository, pin, target, reserve):
    revision = pin["revision"]
    if (build.git(repository, "cat-file", "-t", revision) != "commit"
            or build.git(repository, "rev-parse", revision + "^{tree}") != pin["root_tree"]):
        raise ValueError("LeRobot Git identity differs from the source lock")
    build.sparse_source(repository, revision, PATHS, target, min_free_bytes=reserve)


def inspect(target, pin, version):
    """Bind the bytes that a builder would see, including the package data, README and license."""
    if (build.git(target, "rev-parse", "HEAD") != pin["revision"]
            or build.git(target, "rev-parse", "HEAD^{tree}") != pin["root_tree"]):
        raise ValueError("LeRobot checkout identity mismatch")
    files, packaging = [], {}
    for path in target.rglob("*"):
        if path.is_relative_to(target / ".git") or (path.is_dir() and not path.is_symlink()):
            continue
        name = build.source_path(path.relative_to(target).as_posix())
        if (not path.is_file() or path.resolve() != path
                or (name not in PATHS and not name.startswith("lerobot/"))):
            raise ValueError("Unexpected LeRobot checkout entry")
        payload = path.read_bytes()
        files.append(dict(path=name, size=len(payload), sha256=sha256(payload).hexdigest()))
        if name in PATHS:
            packaging[name] = payload
    files.sort(key=lambda row: row["path"])
    identity = sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if (len(files) != pin["file_count"] or sum(f["size"] for f in files) != pin["bytes"]
            or identity != pin["content_sha256"] or not (target / "lerobot/__init__.py").is_file()):
        raise ValueError("LeRobot source inventory mismatch")
    metadata = tomllib.loads(packaging["pyproject.toml"].decode())
    project = metadata["project"]
    if (project["name"] != "lerobot" or project["version"] != version or project.get("dynamic")
            or project["urls"]["homepage"] != GIT or project["readme"] != "README.md"
            or not project["requires-python"] or not SpecifierSet(project["requires-python"]).contains(
                ENV["python_full_version"])
            or metadata["build-system"] != {"requires": ["poetry-core"], "build-backend": "poetry.core.masonry.api"}
            or metadata["tool"]["poetry"] != {"requires-poetry": ">=2.1"}):
        raise ValueError("LeRobot metadata, Python or build backend differs from the reviewed source")
    return project, dict(root_tree=pin["root_tree"], file_count=len(files), bytes=pin["bytes"],
                         content_sha256=identity, build_system=metadata["build-system"],
                         requires_python=project["requires-python"], paths=list(PATHS),
                         packaging_sha256={r["path"]: r["sha256"] for r in files if r["path"] in PATHS})


def source(store, read, revision, version, *, staged=None):
    key = CHECKOUT, revision
    found = key in store.packs
    result = dict(revision=revision, repository=GIT, version=version, pack_present=found, source_verified=False)
    if not found and staged is None:
        return None, result
    pin = contract(read, revision)
    if staged is not None:
        if found:
            raise ValueError("Cannot replace an existing LeRobot source pack")
        project, evidence = inspect(staged, pin, version)
    else:
        with tempfile.TemporaryDirectory(dir=store.scratch) as scratch:
            target = Path(scratch) / CHECKOUT
            stage(store.repository(*key), pin, target, 0)
            project, evidence = inspect(target, pin, version)
        result["pack_sha256"] = store.packs[key][0]
    return project, dict(result, source_verified=True, **evidence)


def dependencies(project, packages, active):
    """Check the Linux lock edges and selected versions, including nested extras on each edge."""
    if active["lerobot"] or packages["lerobot"]["version"] != project["version"]:
        raise ValueError("Unreviewed LeRobot version or optional dependencies")
    locked, declared = {}, {}
    for edge in packages["lerobot"]["dependencies"]:
        if "marker" in edge and not Marker(edge["marker"]).evaluate(ENV):
            continue
        name = canonicalize_name(edge["name"])
        if name in locked:
            raise ValueError("Duplicate LeRobot dependency in uv.lock")
        locked[name] = sorted(map(canonicalize_name, edge.get("extra", ())))
    for req in map(Requirement, project["dependencies"]):
        if req.marker and not req.marker.evaluate(ENV):
            continue
        name = canonicalize_name(req.name)
        extras = sorted(map(canonicalize_name, req.extras))
        if (req.url or name in declared or name not in active or not set(extras) <= set(active[name])
                or not req.specifier.contains(packages[name]["version"])):
            raise ValueError("LeRobot dependency differs from the candidate: " + name)
        declared[name] = extras
    if declared != locked:
        raise ValueError("LeRobot dependencies or extras differ from uv.lock")
    return {"direct_versions": {k: packages[k]["version"] for k in sorted(locked)},
            "selected_extras": {k: v for k, v in locked.items() if v}}
