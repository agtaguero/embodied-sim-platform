"""Shared pytest configuration for the platform suite."""
import os
from pathlib import Path

import pytest

pytest_plugins = ("tests.control_plane.postgres_fixtures",)

FAKE_DRIVER_BIN = Path(__file__).parent / 'fixtures/bin'
SOFTWARE_HOST_CPU_SLOTS = 8


@pytest.fixture(autouse=True)
def _access_token(monkeypatch):
    """The assembled app reads a deployment token; tests authenticate with it."""
    from tests.control_plane.authenticated import TEST_TOKEN
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", TEST_TOKEN)


@pytest.fixture(autouse=True)
def _software_host(request, monkeypatch):
    """Give software tests one host shape: 8 CPU slots and two healthy fake GPUs.

    Results must not depend on the developer's or CI runner's CPUs, GPUs or
    driver. Discovery parsers stay under test: their tests patch the probes they
    exercise (``subprocess.run``, ``quota_limits``, affinity), which override this.
    Tests marked ``gpu`` keep the real driver and the host CPU allocation.
    """
    if request.node.get_closest_marker('gpu'):
        return
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    monkeypatch.delenv('NVIDIA_VISIBLE_DEVICES', raising=False)
    monkeypatch.setenv('PATH', str(FAKE_DRIVER_BIN) + os.pathsep + os.environ.get('PATH', ''))
    from local_platform.execution_capacity import configuration, service
    for module in (service, configuration):
        monkeypatch.setattr(module, 'available_slots', lambda: SOFTWARE_HOST_CPU_SLOTS)


@pytest.fixture
def execution_capacity(tmp_path):
    """Use the production lease contract in isolated service fixtures."""
    from local_platform.execution_capacity import ExecutionCapacity
    capacity = ExecutionCapacity(tmp_path / 'execution-owner').start()
    try:
        yield capacity
    finally:
        capacity.close()


@pytest.fixture(autouse=True)
def _restore_process_environment():
    """Undo ``os.environ`` changes a test makes in-process.

    Renderer helpers driven in-process by tests (for example the RoboCasa MimicGen
    runtimes and the software-EGL selectors) call ``os.environ.setdefault('MUJOCO_GL',
    'egl')`` and similar. Without this, those settings leak into later tests that
    start native subprocesses, so results depend on collection order.
    ``monkeypatch.setenv`` already restores itself; this covers direct writes.
    """
    saved = dict(os.environ)
    yield
    if os.environ != saved:
        os.environ.clear()
        os.environ.update(saved)
