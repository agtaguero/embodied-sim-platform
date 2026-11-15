"""Explicit shared fixtures; names distinguish independent service owners."""
from tests.generation.test_generation_dataops import store as generation_dataops_store
from tests.generation.test_generation_provider_registry import repository as generation_provider_registry_repository
from tests.generation.test_generation_service import setup as generation_service_setup
from tests.generation.test_robocasa_mimicgen_assets import installation as robocasa_mimicgen_assets_installation
from tests.generation.test_robocasa_mimicgen_multi_door_lineage import frozen_dynamic_bindings as robocasa_mimicgen_multi_door_lineage_frozen_dynamic_bindings
import pytest
from tests.generation import test_robocasa_mimicgen_tasks_lineage as lineage_fixtures


@pytest.fixture
def robocasa_mimicgen_tasks_lineage_frozen_bindings(monkeypatch):
    # The source fixture is autouse only inside its own test module.
    return lineage_fixtures.frozen_bindings.__wrapped__(monkeypatch)


__all__ = ['generation_dataops_store', 'generation_provider_registry_repository', 'generation_service_setup', 'robocasa_mimicgen_assets_installation', 'robocasa_mimicgen_multi_door_lineage_frozen_dynamic_bindings', 'robocasa_mimicgen_tasks_lineage_frozen_bindings']
