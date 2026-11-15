"""Include imported shared native helpers in explicit execution inventories.

This follows only repository-native imports, without importing execution code.
Dynamic provider selection remains bound by reviewed provider registrations.
"""
import ast
from functools import lru_cache
from importlib.util import resolve_name
from pathlib import Path

SELF = "local_platform/native/source_identity.py"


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
    return tuple(sorted(name for name in result if name.startswith("local_platform.native")))


def with_native_dependencies(root, names):
    """Return stable repository-relative paths, including the inventory algorithm."""
    root = Path(root).resolve()
    pending = list(dict.fromkeys([*names, SELF]))
    result = set()
    while pending:
        name = pending.pop()
        if name in result:
            continue
        path = root / name
        if not path.is_file() or any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("Execution source must be an ordinary file: " + name)
        result.add(name)
        if path.suffix != ".py":
            continue
        module = name.removesuffix(".py").replace("/", ".")
        package = module.rsplit(".", 1)[0]
        for dependency in _imports(path.read_bytes(), module, package):
            relative = dependency.replace(".", "/")
            target = relative + ".py"
            if (root / relative / "__init__.py").is_file():
                target = relative + "/__init__.py"
            if (root / target).is_file():
                pending.extend((target, "local_platform/native/__init__.py"))
    return sorted(result)


def shared_execution_sources():
    """Reviewed process/qualification core used by benchmark preflights."""
    return ["local_platform/native/" + name + ".py" for name in (
        "__init__", "source_identity", "serde", "leases", "environment",
        "qualification", "qualification_inputs", "policy_protocol", "artifacts",
        "processes", "runtime_identity", "input_identity")]
