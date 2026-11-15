"""Explicit fake native controller exports for engine-free PPO contract tests."""
import sys
from types import ModuleType, SimpleNamespace

import pytest

CONTROLLERS = {name: type(name, (SimpleNamespace,), {}) for name in (
    'PDJointPosController', 'PDJointPosMimicController', 'PDEEPosController', 'PDEEPoseController',
)}


@pytest.fixture(autouse=True)
def native_controller_types(monkeypatch):
    module = ModuleType('mani_skill.agents.controllers')
    for name, cls in CONTROLLERS.items():
        setattr(module, name, cls)
    monkeypatch.setitem(sys.modules, module.__name__, module)
