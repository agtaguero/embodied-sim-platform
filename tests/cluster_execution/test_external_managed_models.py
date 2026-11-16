"""Real managed host/session lifecycle with an explicitly synthetic adapter."""
import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifacts import digest
from local_platform.cluster_execution.external_models import (
    ADMISSION_SCHEMA, _ExternalProjection, _verify_projection, managed_host,
)
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.external_policy import ExternalControlClient, ExternalSessions
from local_platform.integration.external_bindings import descriptor_digest
from local_platform.models.policy_client import PolicyClientV2
from tests.models.test_external_policy_sessions import ExplicitProtocolAdapter, config_for, descriptor, host_config, observation

ROOT = Path(__file__).resolve().parents[2]


class BudgetAdapter(ExplicitProtocolAdapter):
    def validation_report(self):
        return {**super().validation_report(),
                'cpu_slots': os.environ.get('SIM_PLATFORM_CPU_SLOTS'),
                'memory_mib': os.environ.get('SIM_PLATFORM_MEMORY_MIB'),
                'callback_token_present': 'SIM_PLATFORM_WORKER_TOKEN' in os.environ,
                'model_host_token_present': 'SIM_PLATFORM_MANAGED_MODEL_TOKEN' in os.environ}


def create_budget_adapter(config, request):
    return BudgetAdapter(config, request)


def context_at(tmp_path, monkeypatch):
    runtime, output = tmp_path / 'runtime', tmp_path / 'output'
    runtime.mkdir(); output.mkdir()
    config = host_config(tmp_path / 'unused-host-state')
    config['adapter_factory'] = __name__ + ':create_budget_adapter'
    (runtime / 'model.json').write_text(json.dumps(config))
    monkeypatch.setenv('PYTHONPATH', str(ROOT))
    context = SimpleNamespace(runtime_root=runtime, output=output, log_bytes=1024**2,
        environment={**os.environ, 'SIM_PLATFORM_CPU_SLOTS': '2', 'SIM_PLATFORM_MEMORY_MIB': '128',
                     'SIM_PLATFORM_WORKER_TOKEN': 'must-not-reach-model-host'},
        stop=threading.Event(), envelope={'image_digest': 'image@sha256:' + 'a' * 64,
            'profile_sha256': 'b' * 64, 'attempt_id': 'attempt-managed-test'})
    deadline = time.monotonic() + 30
    def check():
        if context.stop.is_set() or time.monotonic() > deadline:
            raise RuntimeError('Task allocation cancelled or expired')
    context.check = check
    context.cancelled = context.stop.is_set
    return context


def test_managed_host_real_session_inherits_budget_and_erases_private_state(tmp_path, monkeypatch):
    context = context_at(tmp_path, monkeypatch)
    monkeypatch.setenv('SIM_PLATFORM_MANAGED_MODEL_TOKEN', 'previous-private-token')
    with managed_host(context, {'config_path': 'model.json'}) as (endpoint, auth_env):
        control = ExternalControlClient(endpoint, auth_env)
        assert control.describe_model() == descriptor()
        config = config_for(endpoint)
        config['external_service']['auth_env'] = auth_env
        sessions = ExternalSessions(tmp_path / 'sessions')
        with sessions.session(config) as ready:
            assert ready['validation'] == {'test_only': True, 'synthetic_protocol_fixture': True,
                'cpu_slots': '2', 'memory_mib': '128', 'callback_token_present': False,
                'model_host_token_present': False}
            policy = PolicyClientV2(**{key: ready[key] for key in ('endpoint', 'scope', 'binding', 'token', 'integration_plan')})
            try:
                episode = policy.open_episode('test-env', 'test-episode', 42)
                action = policy.act_observation(episode, 'test-env', 'test-episode', 1, observation(),
                                                instruction='move a block', task_id='test-task')
                assert action.action['sample_period_s'] == .05
                policy.close_episode(episode, 'test-env', 'test-episode')
            finally:
                policy.close()
        assert control.query(ready['session_id'])['state'] == 'CLOSED'
        sessions.close()
    assert not (context.output / '.managed-model-private').exists()
    assert not (tmp_path / 'unused-host-state').exists()
    assert os.environ['SIM_PLATFORM_MANAGED_MODEL_TOKEN'] == 'previous-private-token'
    with pytest.raises(ConnectionRefusedError):
        control.describe_model()


def test_managed_host_rejects_image_configuration_change_and_stops_process(tmp_path, monkeypatch):
    context = context_at(tmp_path, monkeypatch)
    with pytest.raises(AttemptFenced, match='changed during execution'):
        with managed_host(context, {'config_path': 'model.json'}) as (endpoint, auth_env):
            control = ExternalControlClient(endpoint, auth_env)
            assert control.describe_model() == descriptor()
            (context.runtime_root / 'model.json').write_text('{}')
    assert not (context.output / '.managed-model-private').exists()
    with pytest.raises(ConnectionRefusedError):
        control.describe_model()


def proof_for(context):
    declaration = descriptor()
    proof = {'schema': ADMISSION_SCHEMA, 'model': {'id': 'mv_managed', 'descriptor': declaration,
        'content_sha256': descriptor_digest(declaration), 'algorithm': declaration['algorithm']},
        'deployment': {'id': 'md_managed', 'content_sha256': 'c' * 64,
                       'endpoint_url': 'http://127.0.0.1:12345', 'auth_env_var': 'UNUSED_OLD_HOST'},
        'consumer_runtime_identity': 'd' * 64,
        'managed_deployment': {'image_digest': context.envelope['image_digest'],
                               'profile_sha256': context.envelope['profile_sha256']},
        'report': {'session_released': True}, 'checks': {'physical_io': True}}
    proof['proof_sha256'] = digest(proof)
    return proof


def test_external_projection_keeps_model_kind_and_binding_independent_of_pod_port(tmp_path, monkeypatch):
    context = context_at(tmp_path, monkeypatch)
    proof = proof_for(context)
    first = _ExternalProjection(proof, context, 'http://127.0.0.1:8080', 'AUTH_ONE', tmp_path / 'one')
    second = _ExternalProjection(proof, context, 'http://127.0.0.1:9090', 'AUTH_TWO', tmp_path / 'two')
    assert first.model('mv_managed')['model_kind'] == 'external_policy_v2'
    assert first.evaluation_binding('mv_managed') == second.evaluation_binding('mv_managed')
    assert first.evaluation_binding('mv_managed')['runtime']['deployment'] == 'kubernetes_managed_external_v1'
    with pytest.raises(ValueError, match='selected'):
        first.model('mv_other')


@pytest.mark.parametrize('change', ['profile', 'image', 'failed-check', 'unreleased', 'digest'])
def test_projection_rejects_stale_or_failed_admission(tmp_path, monkeypatch, change):
    context = context_at(tmp_path, monkeypatch)
    proof = proof_for(context)
    if change == 'profile':
        proof['managed_deployment']['profile_sha256'] = 'e' * 64
    elif change == 'image':
        proof['managed_deployment']['image_digest'] = 'other@sha256:' + 'f' * 64
    elif change == 'failed-check':
        proof['checks']['physical_io'] = False
    elif change == 'unreleased':
        proof['report']['session_released'] = False
    if change != 'digest':
        proof['proof_sha256'] = digest({key: value for key, value in proof.items() if key != 'proof_sha256'})
    else:
        proof['proof_sha256'] = '0' * 64
    with pytest.raises(AttemptFenced):
        _verify_projection(proof, image=context.envelope['image_digest'], profile=context.envelope['profile_sha256'])
