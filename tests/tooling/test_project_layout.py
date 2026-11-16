"""Canonical project resources and commands must work without compatibility links."""
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def test_canonical_resources_do_not_depend_on_legacy_links():
    for directory in ("apps/web", "tests", "config/runtime-specs", "config/requirements", "contracts"):
        assert (ROOT / directory).is_dir()
        assert not (ROOT / directory).is_symlink()
    for old in ("web", "tests_local", "runtime-specs", "requirements-local.txt", "requirements-local.lock.txt", "embodied_platform_v0_6_1"):
        assert not (ROOT / old).exists()
        assert not (ROOT / old).is_symlink()
    assert (ROOT / "contracts/policy_v2.proto").is_file()
    assert (ROOT / "config/runtime-specs/libero/tasks.json").is_file()


def test_shell_root_resolution_ignores_caller_directory(tmp_path):
    helper = ROOT / "scripts/lib/project_root.sh"
    for script in ("scripts/run_local.sh", "scripts/setup/setup_local.sh", "scripts/setup/setup_benchmarks.sh"):
        # Only source the root helper; never run installation as a test.
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; sim_platform_root "$2"', "layout-test", str(helper), str(ROOT / script)],
            cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10,
        )
        assert Path(result.stdout.strip()) == ROOT


def test_validation_entrypoint_works_outside_project(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/validation/validate_benchmark_tasks.py"), "--help"],
        cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10,
    )
    assert "--benchmark" in result.stdout


def test_tests_are_grouped_into_domain_packages():
    tests = ROOT / "tests"
    groups = {"control_plane", "cluster_execution", "native_execution", "evaluation", "models", "generation",
              "data_assets", "resources", "tooling"}
    assert (tests / "__init__.py").is_file()
    assert sorted(path.name for path in tests.glob("*.py")) == ["__init__.py", "conftest.py"]
    packages = {path.name for path in tests.iterdir() if path.is_dir() and path.name not in {"fixtures", "__pycache__"}}
    assert packages == groups
    for group in groups:
        assert (tests / group / "__init__.py").is_file()
        assert not [path for path in (tests / group).iterdir() if path.is_dir() and path.name != "__pycache__"]
