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
                   cwd=Path(__file__).resolve().parents[1],
                   env={**os.environ, "SIM_PLATFORM_DATA": str(data), "PYTHONDONTWRITEBYTECODE": "1"},
                   check=True, capture_output=True, text=True, timeout=15)
    assert not data.exists()
