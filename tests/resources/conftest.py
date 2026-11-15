"""Explicit shared fixtures; names distinguish independent service owners."""
from tests.resources.test_asset_inspection_api import api as asset_inspection_api_api
from tests.resources.test_composed_task_worker import native_request as composed_task_worker_native_request
from tests.resources.resource_evaluation_fixtures import saved_source as resource_evaluation_fixtures_saved_source

__all__ = ['asset_inspection_api_api', 'composed_task_worker_native_request', 'resource_evaluation_fixtures_saved_source']
