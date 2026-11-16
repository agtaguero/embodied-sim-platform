"""Repository-owned provider registration and scoped implementation identities.

Registrations are reviewed source files, never request-supplied import paths.
Adding an unrelated registration changes neither the frozen worker core nor
an existing provider's capability identity.
"""
from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path, PurePosixPath
import re
from .identity import WORKER_SOURCES
from ..native.source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "generation-provider.v1"
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
FIELDS = {"schema_version", "id", "module", "sources", "resource_mode"}
# The catalog validates and applies this optional declaration; workers never read it.
OPTIONAL_FIELDS = {"catalog"}
COMMON_SOURCES = WORKER_SOURCES


def _name(value):
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise ValueError("Provider and module names must be lowercase short identifiers")
    return value


def _source(root, name):
    """Resolve a source path without traversal or symlink indirection."""
    if not isinstance(name, str) or len(name) > 240 or "\\" in name:
        raise ValueError("Invalid provider source path")
    relative = PurePosixPath(name)
    if (relative.is_absolute() or not relative.parts or str(relative) != name
            or any(part in {".", "..", "__pycache__"} or part.startswith(".") for part in relative.parts)
            or relative.parts[0] not in {"local_platform", "config", "contracts"}):
        raise ValueError("Provider source path must stay inside repository source directories")
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("Provider source paths cannot contain symbolic links")
    if not path.exists() or not path.resolve().is_relative_to(root):
        raise ValueError("Provider source is missing or outside the repository: " + name)
    return path


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate provider registration field: " + key)
        result[key] = value
    return result


def registration(provider, root=None):
    """Read one fixed-schema local registration; unknown providers fail closed."""
    root = Path(root or ROOT).resolve()
    provider = _name(provider)
    name = "local_platform/generation/providers/" + provider + ".json"
    try:
        path = _source(root, name)
    except ValueError as exc:
        raise ValueError("Generation provider is not registered: " + provider) from exc
    try:
        value = json.loads(path.read_text(), object_pairs_hook=_unique_object)
    except (OSError, ValueError) as exc:
        raise ValueError("Invalid provider registration: " + provider) from exc
    if (not isinstance(value, dict) or not FIELDS <= set(value) <= FIELDS | OPTIONAL_FIELDS
            or value["schema_version"] != SCHEMA or value["id"] != provider
            or not isinstance(value.get("catalog", {}), dict)):
        raise ValueError("Invalid provider registration schema: " + provider)
    _name(value["module"])
    if value["resource_mode"] not in {"gpu", "cpu_shared"}:
        raise ValueError("Provider resource_mode must declare gpu or cpu_shared")
    sources = value["sources"]
    if (not isinstance(sources, list) or len(sources) > 64
            or any(not isinstance(source, str) for source in sources)
            or len(set(sources)) != len(sources)):
        raise ValueError("Provider sources must be a bounded list of unique source paths")
    for source in sources:
        _source(root, source)
    _module_source(value["module"], root)
    return value


def resource_mode(provider):
    """Resource demand belongs to the verified provider, never client labels."""
    return registration(provider)["resource_mode"]


def _module_source(module, root):
    prefix = "local_platform/generation/" + _name(module)
    file = root / (prefix + ".py")
    package = root / prefix
    if file.exists() and package.exists():
        raise ValueError("Provider module cannot be both a file and a package")
    if file.exists():
        path = _source(root, prefix + ".py")
        if not path.is_file():
            raise ValueError("Provider module must be a regular Python file")
        return path
    directory = _source(root, prefix)
    if not directory.is_dir() or not _source(root, prefix + "/__init__.py").is_file():
        raise ValueError("Provider module must be a local Python module or package")
    return directory


def _files(path):
    if path.is_file():
        return {path}
    if not path.is_dir():
        raise ValueError("Provider sources must be regular files or source directories")
    result = set()
    for child in path.rglob("*"):
        if "__pycache__" in child.relative_to(path).parts or child.suffix in {".pyc", ".pyo"}:
            continue
        if child.is_symlink():
            raise ValueError("Provider source directories cannot contain symbolic links")
        if child.is_file():
            result.add(child)
        elif not child.is_dir():
            raise ValueError("Provider source directory contains a non-regular entry")
    return result


def code_sources(provider, root=None):
    """Selected registration/module, explicit dependencies, common code and their full import closure."""
    root = Path(root or ROOT).resolve()
    value = registration(provider, root)
    paths = {_source(root, "local_platform/generation/providers/" + provider + ".json")}
    for source in (*COMMON_SOURCES, *value["sources"]):
        paths.update(_files(_source(root, source)))
    paths.update(_files(_module_source(value["module"], root)))
    return with_execution_dependencies(root, [p.relative_to(root).as_posix() for p in paths])


def code_identity(provider, root=None):
    """Hash the provider's complete source inventory."""
    root = Path(root or ROOT).resolve()
    content = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in code_sources(provider, root)}
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_provider(provider):
    """Import only the module selected by a repository-owned registration."""
    value = registration(provider)
    source = _module_source(value["module"], ROOT)
    expected = source / "__init__.py" if source.is_dir() else source
    module = importlib.import_module("local_platform.generation." + value["module"])
    if Path(getattr(module, "__file__", "")).resolve() != expected.resolve():
        raise ValueError("Generation provider imported a different source checkout")
    if not callable(getattr(module, "generate", None)):
        raise ValueError("Generation provider does not define generate")
    return module
