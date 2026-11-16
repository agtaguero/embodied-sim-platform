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
