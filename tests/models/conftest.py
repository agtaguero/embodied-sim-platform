"""Explicit shared fixtures; names distinguish independent service owners."""
from tests.models.test_external_policy_sessions import serve as external_policy_sessions_serve
from tests.resources.test_resource_evaluation_service import setup as resource_evaluation_service_setup
from tests.models.test_vla_policy import observation as vla_policy_observation

__all__ = ['external_policy_sessions_serve', 'resource_evaluation_service_setup', 'vla_policy_observation']
