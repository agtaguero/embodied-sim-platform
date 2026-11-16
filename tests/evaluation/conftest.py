"""Explicit shared fixtures; names distinguish independent service owners."""
from tests.evaluation.test_evaluation_comparison import saved as evaluation_comparison_saved
from tests.native_execution.test_libero_native_service import fixture as libero_native_service_fixture

__all__ = ['evaluation_comparison_saved', 'libero_native_service_fixture']
