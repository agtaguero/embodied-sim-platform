"""Explicit shared fixtures; names distinguish independent service owners."""
import pytest

from tests.fixtures.robotwin_assets import make_source
from tests.native_execution.test_maniskill_native_service import fixture as maniskill_native_service_fixture
from tests.native_execution.test_robocasa_model_registry import service as robocasa_model_registry_service
from tests.native_execution.test_robocasa_policy import backend as robocasa_policy_backend
from tests.native_execution.test_robotwin_locked_evaluator import evaluator as robotwin_locked_evaluator_evaluator
from tests.native_execution.test_robotwin_model_registry import service as robotwin_model_registry_service

robotwin_asset_fixtures_source = pytest.fixture(make_source)

__all__ = ['maniskill_native_service_fixture', 'robocasa_model_registry_service', 'robocasa_policy_backend', 'robotwin_asset_fixtures_source', 'robotwin_locked_evaluator_evaluator', 'robotwin_model_registry_service']
