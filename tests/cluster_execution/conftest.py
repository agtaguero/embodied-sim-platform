"""Keep synthetic Docker engines independent of concurrent workstation builds."""
import os

import pytest


@pytest.fixture
def isolated_engine_lock(monkeypatch):
    from scripts.dev import offline_docker
    name = b"\0sim-platform.synthetic-engine." + os.urandom(16)
    monkeypatch.setattr(offline_docker, "ENGINE_LOCK", name)
    return name
