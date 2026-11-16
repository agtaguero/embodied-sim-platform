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


def test_domain_packages_never_import_the_application_assembly():
    # app/ wires every domain; a domain importing it back recreates package cycles.
    import ast
    from importlib.util import resolve_name
    root = Path(__file__).resolve().parents[2] / "local_platform"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if relative.parts[0] in {"app", "server.py"}:
            continue
        package = ".".join(("local_platform", *relative.parent.parts))
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
                names = [base, *(base + "." + alias.name for alias in node.names)]
            else:
                continue
            if any(name == "local_platform.app" or name.startswith("local_platform.app.") for name in names):
                offenders.append(str(relative))
    assert offenders == []


def _package_imports():
    """Top-level package edges, including function-local and literal computed imports."""
    import ast
    from importlib.util import resolve_name
    root = Path(__file__).resolve().parents[2] / "local_platform"
    packages = {path.name for path in root.iterdir() if path.is_dir() and (path / "__init__.py").exists()}
    edges = {}
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if len(relative.parts) == 1:
            continue
        source = relative.parts[0]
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


# Two-way imports still to remove (see docs/design/roadmap.md). The list must
# match exactly: a new pair fails, and a removed pair must be deleted here.
KNOWN_TWO_WAY_IMPORTS = {
    ("cluster_execution", "data_assets"), ("cluster_execution", "generation"),
    ("cluster_execution", "generation_control"), ("cluster_execution", "resource_evaluation"),
    ("cluster_execution", "runs"), ("native", "vla"),
}


def test_top_level_packages_never_import_each_other_both_ways():
    edges = _package_imports()
    pairs = {(a, b) for a in edges for b in edges[a] if a < b and a in edges.get(b, {})}
    unexpected = sorted((a, b, edges[a][b], edges[b][a]) for a, b in pairs - KNOWN_TWO_WAY_IMPORTS)
    assert unexpected == []
    assert sorted(KNOWN_TWO_WAY_IMPORTS - pairs) == []
