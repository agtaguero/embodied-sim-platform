"""Shared pytest configuration for the platform suite."""
import os

import pytest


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
