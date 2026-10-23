"""Compatibility for callers and recorded paths that predate the directory layout."""
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_existing_callers_keep_access_to_moved_files():
    # These legacy paths are consumed by startup, installation, model identity,
    # archived tools and previously published documentation.
    paths = {
        "web/package.json": "apps/web/package.json",
        "tests_local/test_server.py": "tests/test_server.py",
        "runtime-specs/libero/tasks.json": "config/runtime-specs/libero/tasks.json",
        "requirements-local.txt": "config/requirements/local.in",
        "requirements-local.lock.txt": "config/requirements/local.lock.txt",
        "embodied_platform_v0_6_1/Makefile": "archive/embodied_platform_v0_6_1/Makefile",
        "embodied_platform_v0_6_1/contracts/policy_v2.proto": "contracts/policy_v2.proto",
        "docs/validation-vla-same-case.json": "docs/validation/validation-vla-same-case.json",
    }
    for old, current in paths.items():
        assert (ROOT / old).samefile(ROOT / current), old


def test_shell_root_resolution_ignores_caller_directory(tmp_path):
    helper = ROOT / "scripts/lib/project_root.sh"
    for script in ("scripts/run_local.sh", "scripts/setup_local.sh", "scripts/setup/setup_local.sh"):
        # Only source the root helper; never run installation as a test.
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; sim_platform_root "$2"', "layout-test", str(helper), str(ROOT / script)],
            cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10,
        )
        assert Path(result.stdout.strip()) == ROOT


def test_old_and_new_validation_entrypoints_work_outside_project(tmp_path):
    outputs = []
    for path in ("scripts/validate_benchmark_tasks.py", "scripts/validation/validate_benchmark_tasks.py"):
        result = subprocess.run(
            [sys.executable, str(ROOT / path), "--help"], cwd=tmp_path,
            capture_output=True, text=True, check=True, timeout=10,
        )
        assert "--benchmark" in result.stdout
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1]
