"""Shared pytest configuration for the platform suite."""
import os

import pytest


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
