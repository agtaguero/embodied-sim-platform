"""Bind repository code reached through the shared native layer.

Explicit execution inventories bind every ``local_platform.native`` helper their
listed files import. The native layer is the common execution core, so every
repository module it imports is bound as well, together with each executed
package ``__init__``. Sources are parsed, never imported. Dynamic provider
selection remains bound by reviewed provider registrations.
"""
import ast
from functools import lru_cache
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SELF = "local_platform/native/source_identity.py"
NATIVE = "local_platform.native"


@lru_cache(maxsize=1024)
def _imports(content, module, package):
    result = set()
    for node in ast.walk(ast.parse(content)):
        if isinstance(node, ast.Import):
            result.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
            result.add(name)
            result.update(name + "." + alias.name for alias in node.names)
    return tuple(sorted(name for name in result if name.split(".")[0] == "local_platform"))


def _executed_files(root, name):
    """Repository files run by importing a dotted name: each package level, then the module."""
    parts, files = name.split("."), []
    for end in range(1, len(parts) + 1):
        relative = "/".join(parts[:end])
        if (root / relative / "__init__.py").is_file():
            files.append(relative + "/__init__.py")
        elif (root / (relative + ".py")).is_file():
            files.append(relative + ".py")
    return files


def with_native_dependencies(root, names):
    """Return stable repository-relative paths, including the inventory algorithm."""
    root = Path(root).resolve()
    pending = [(name, False) for name in dict.fromkeys([*names, SELF])]
    result, core = set(), set()
    while pending:
        name, from_core = pending.pop()
        if name in core or (name in result and not from_core):
            continue
        path = root / name
        if not path.is_file() or any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("Execution source must be an ordinary file: " + name)
        result.add(name)
        follow_all = from_core or name.startswith(NATIVE.replace(".", "/") + "/")
        if follow_all:
            core.add(name)
        if path.suffix != ".py":
            continue
        module = name.removesuffix(".py").replace("/", ".")
        package = module.rsplit(".", 1)[0]
        for dependency in _imports(path.read_bytes(), module, package):
            if follow_all or dependency == NATIVE or dependency.startswith(NATIVE + "."):
                pending.extend((target, True) for target in _executed_files(root, dependency))
    return sorted(result)


def shared_execution_sources():
    """Reviewed process/qualification core used by benchmark preflights."""
    return ["local_platform/native/" + name + ".py" for name in (
        "__init__", "source_identity", "serde", "leases", "environment",
        "qualification", "qualification_inputs", "policy_protocol", "artifacts",
        "processes", "runtime_identity", "input_identity")]


def execution_sources(names):
    """A benchmark inventory: explicit sources, the reviewed core and the native code they reach."""
    return with_native_dependencies(ROOT, [*names, *shared_execution_sources()])
