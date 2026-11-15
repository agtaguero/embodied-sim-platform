"""Bind complete repository import closures without importing execution code.

Explicit entries and data files seed the closure. All local_platform imports,
including function-local and literal dynamic imports, bind their package entry
files and recursive dependencies. Runtime-selected entries come from fixed
registrations; they are verified independently before their dynamic import.
"""
import ast
from functools import lru_cache
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SELF = "local_platform/native/source_identity.py"


@lru_cache(maxsize=1024)
def _imports(content, module, package):
    result = set()
    tree = ast.parse(content)
    importlib_names = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                       for alias in node.names if alias.name == 'importlib'}
    loaders = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
               and node.module == 'importlib' for alias in node.names if alias.name == 'import_module'}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
            result.add(name)
            result.update(name + "." + alias.name for alias in node.names)
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            function = node.func
            is_loader = (isinstance(function, ast.Name) and function.id in {*loaders, '__import__'}
                         or isinstance(function, ast.Attribute) and function.attr == 'import_module'
                         and isinstance(function.value, ast.Name) and function.value.id in importlib_names)
            name = node.args[0].value
            if is_loader and isinstance(name, str) and name.startswith('local_platform.'):
                result.add(name)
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


def with_execution_dependencies(root, names):
    """Close explicit entry/data files over every repository import, without importing them.

    Function-local and literal dynamic imports count too. Runtime-selected module
    names must be seeded by their fixed registration/dispatcher before execution.
    External packages and native assets retain their separate runtime identities.
    """
    root = Path(root).resolve()
    pending = list(dict.fromkeys([*names, SELF]))
    result = set()
    while pending:
        name = pending.pop()
        if name in result:
            continue
        relative = Path(name)
        path = root / relative
        if (relative.is_absolute() or '..' in relative.parts or relative.as_posix() != name
                or not path.is_file() or any(p.is_symlink() for p in (path, *path.parents))):
            raise ValueError('Execution source must be an ordinary file: ' + name)
        result.add(name)
        if path.suffix == '.py':
            module = name.removesuffix('.py').replace('/', '.')
            package = module.rsplit('.', 1)[0]
            if module.startswith('local_platform.'):
                pending.extend(_executed_files(root, module))
            pending.extend(target for dependency in _imports(path.read_bytes(), module, package)
                           for target in _executed_files(root, dependency))
    return sorted(result)


def shared_execution_sources():
    """Reviewed process/qualification core used by benchmark preflights."""
    return ["local_platform/native/" + name + ".py" for name in (
        "__init__", "source_identity", "serde", "leases", "environment",
        "qualification", "qualification_inputs", "policy_protocol", "artifacts",
        "processes", "runtime_identity", "input_identity")]


def execution_sources(names):
    """A benchmark inventory closed over its entries and shared execution core."""
    return with_execution_dependencies(ROOT, [*names, *shared_execution_sources()])
