"""Control-plane libraries must be usable without creating a service or database."""
import os
from pathlib import Path
import subprocess
import sys


def test_importing_run_libraries_does_not_construct_an_application(tmp_path):
    data = tmp_path / "unused-service-data"
    code = """
import sys
from local_platform.runs.manager import Manager
from local_platform.runs.repository import Store
from local_platform.app.factory import create_app
assert 'local_platform.server' not in sys.modules
assert not any(name in sys.modules for name in ('torch', 'jax', 'mujoco', 'sapien'))
"""
    subprocess.run([sys.executable, "-B", "-c", code],
                   cwd=Path(__file__).resolve().parents[2],
                   env={**os.environ, "SIM_PLATFORM_DATA": str(data), "PYTHONDONTWRITEBYTECODE": "1"},
                   check=True, capture_output=True, text=True, timeout=15)
    assert not data.exists()


# Composition roots wire every domain: app/ for the controller process and
# cluster_pod/ for a Kubernetes attempt. A domain importing one back recreates
# package cycles; the controller never loads the Pod registry either.
COMPOSITION_ROOTS = {"app": {"app", "server.py"}, "cluster_pod": {"cluster_pod"}}


def test_domain_packages_never_import_a_composition_root():
    import ast
    from importlib.util import resolve_name
    root = Path(__file__).resolve().parents[2] / "local_platform"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        roots = [name for name, owners in COMPOSITION_ROOTS.items() if relative.parts[0] not in owners]
        package = ".".join(("local_platform", *relative.parent.parts))
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
                names = [base, *(base + "." + alias.name for alias in node.names)]
            else:
                continue
            for target in roots:
                prefix = "local_platform." + target
                if any(name == prefix or name.startswith(prefix + ".") for name in names):
                    offenders.append((str(relative), target))
    assert offenders == []


def _package_imports():
    """Top-level package/module edges, including function-local and literal computed imports."""
    import ast
    from importlib.util import resolve_name
    root = Path(__file__).resolve().parents[2] / "local_platform"
    packages = {path.name for path in root.iterdir() if path.is_dir() and (path / "__init__.py").exists()}
    packages |= {path.stem for path in root.glob("*.py") if path.name != "__init__.py"}
    edges = {}
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if relative.name == "__init__.py" and len(relative.parts) == 1:
            continue
        source = relative.parts[0].removesuffix(".py")
        package = ".".join(("local_platform", *relative.parent.parts))
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
                names = [base, *(base + "." + alias.name for alias in node.names)]
            elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) == "import_module"
                  and node.args):
                literal = node.args[0].left if isinstance(node.args[0], ast.BinOp) else node.args[0]
                names = [literal.value] if isinstance(literal, ast.Constant) and isinstance(literal.value, str) else []
            else:
                continue
            for name in names:
                parts = name.split(".")
                if parts[0] == "local_platform" and len(parts) > 1 and parts[1] in packages and parts[1] != source:
                    edges.setdefault(source, {}).setdefault(parts[1], str(relative))
    return edges


def _cycle(edges):
    """One import cycle as [(package, importing file), ...], or [] for a DAG."""
    state, stack = {}, []
    def visit(node):
        state[node] = "open"
        stack.append(node)
        for target in sorted(edges.get(node, {})):
            if state.get(target) == "open":
                path = stack[stack.index(target):] + [target]
                return [(a, edges[a][b]) for a, b in zip(path, path[1:])]
            if target not in state and (found := visit(target)):
                return found
        stack.pop()
        state[node] = "done"
        return []
    for node in sorted(edges):
        if node not in state and (found := visit(node)):
            return found
    return []


def test_top_level_packages_form_an_acyclic_import_graph():
    # Cross-domain wiring goes through composition roots or injected adapters.
    assert _cycle(_package_imports()) == []


def test_cycle_detection_reports_the_importing_files():
    edges = {"a": {"b": "a/x.py"}, "b": {"c": "b/y.py"}, "c": {"a": "c/z.py"}, "d": {"a": "d.py"}}
    assert _cycle(edges) == [("a", "a/x.py"), ("b", "b/y.py"), ("c", "c/z.py")]
    del edges["c"]["a"]
    assert _cycle(edges) == []
