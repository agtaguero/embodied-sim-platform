"""Bind immutable external versions without rewriting local model histories."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys

from fastapi import HTTPException

from local_platform.native.source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]
EXTERNAL_KIND = 'external_policy_v2'
MODEL_KINDS = {'vision_language_action', EXTERNAL_KIND}


# The consumer check and clients, plus this repository's host/worker pair and its
# opt-in reference factory. Operators may configure other host factories; those
# are bound by the external model version, not by this consumer identity.
CONSUMER_ENTRIES = tuple('local_platform/' + name for name in (
    'model_entry/validation.py', 'model_entry/control.py', 'models/policy_client.py', 'external_policy/client.py',
    'external_policy/host.py', 'external_policy/supervisor.py', 'external_policy/worker.py',
    'external_policy/reference.py', 'models/policy_runtime.py'))


def consumer_sources():
    """Repository code of the external-policy consumer, closed over its imports."""
    return with_execution_dependencies(ROOT, list(CONSUMER_ENTRIES))


def consumer_identity():
    """Content identity, independent of checkout/mount paths; never imports ML."""
    value = {'schema_version': 'external-policy-consumer.v1',
             'python': sys.version.split()[0],
             'packages': {name: importlib.metadata.version(name) for name in ('grpcio', 'numpy', 'pydantic')},
             'sources': {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in consumer_sources()}}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def version_reference(model):
    return {key: model[key] for key in ('id', 'content_sha256', 'descriptor')}


def external_config(model, deployment, scope, integration, protocol):
    return {
        'external_service': {'endpoint': deployment['endpoint_url'], 'auth_env': deployment['auth_env_var']},
        'model_version': version_reference(model),
        'scope': scope,
        'binding': {'model_id': model['id'], 'model_manifest_sha256': model['content_sha256'],
                    'policy_runtime_release_id': 'external-policy-v2.v1',
                    'policy_adapter_release_id': model['descriptor']['release_id'],
                    'io_profile_id': integration['input_profile'], 'execution_profile_id': protocol['id']},
        'integration_plan': integration,
        'max_contexts': 1, 'max_episodes': max(2, protocol['episodes']),
        'max_episode_commands': protocol['max_steps'], 'max_prediction_compute_ms': 300000,
        'rpc_wait_timeout_ms': 5000, 'recovery_deadline_ms': 600000,
        'startup_timeout_seconds': 1800, 'lease_seconds': 60,
    }


class VersionedModels:
    """Delegate legacy behavior; only explicit mv_ identities use external IO."""
    def __init__(self, legacy, registry, sessions, validations, cleanup, *, identity=None):
        self.legacy, self.registry, self.sessions, self.validations = legacy, registry, sessions, validations
        self.cleanup = cleanup
        self.current_identity = identity or (lambda: consumer_identity())

    def __getattr__(self, name):
        return getattr(self.legacy, name)

    def list(self, table='models'):
        values = self.legacy.list(table)
        if table == 'models':
            values += self.registry.models(consumer_runtime_identity=self.current_identity())
        return values

    def model(self, identifier):
        if identifier.startswith('mv_'):
            return self.registry.model(identifier, consumer_runtime_identity=self.current_identity())
        return self.legacy.model(identifier)

    def evaluation_binding(self, identifier, task_id=None, init_state_index=0, episodes=1):
        if not identifier.startswith('mv_'):
            return self.legacy.evaluation_binding(identifier, task_id, init_state_index, episodes)
        model = self.model(identifier)
        if model['status'] != 'READY':
            raise HTTPException(409, '所选固定模型版本尚未通过当前部署与客户端的真实观测动作检查')
        deployment = model['deployment']
        # This default is replaced by the exact task/protocol during plan creation.
        from local_platform.integration.native_profile import protocol as libero_protocol
        from ..runners.libero import TASK_IDS
        from local_platform.native.serde import digest
        protocol = libero_protocol(task_id or TASK_IDS[0], init_state_index, episodes)
        protocol['note'] = 'External provider-declared model; protocol IO admission is not task success or weight attestation.'
        return {'model_id': identifier, 'model_manifest_sha256': model['content_sha256'],
                'weights_sha256': model['weights_sha256'], 'weights_attestation': 'provider_declared',
                'model_version': version_reference(model),
                'deployment': {key: deployment[key] for key in ('id', 'content_sha256', 'endpoint_url', 'auth_env_var')},
                'validation_id': model['validation']['id'],
                'protocol': protocol, 'protocol_sha256': digest(protocol),
                'runtime': {'deployment': 'external_v2_session', 'consumer_sha256': self.current_identity(),
                            'release_id': model['descriptor']['release_id'],
                            'deployment_id': deployment['id'], 'deployment_sha256': deployment['content_sha256']}}

    def policy_config(self, run):
        fixed = run['execution_binding']['policy']
        if not fixed['model_id'].startswith('mv_'):
            return self.legacy.policy_config(run)
        fresh = self.evaluation_binding(fixed['model_id'])
        for key in ('model_id', 'model_manifest_sha256', 'weights_sha256', 'runtime', 'model_version', 'deployment', 'validation_id'):
            if fresh.get(key) != fixed.get(key):
                raise RuntimeError('冻结的外部模型、部署或验证身份已变化，请重新创建计划')
        from ..integration import verify_binding
        integration = verify_binding(fixed['integration_plan'])
        model = self.model(fixed['model_id'])
        scope = {'project_id': 'local-default', 'run_id': run['id'], 'attempt_id': 'attempt-1',
                 'shard_id': 'shard-0', 'policy_epoch': run['_policy_epoch']}
        config = external_config(model, model['deployment'], scope, integration, fixed['protocol'])
        config['model_identity'] = fixed
        config['validation'] = model['validation']
        return config

    def start(self):
        self.cleanup.start()
        self.legacy.start()
        self.validations.start()

    def close(self):
        self.validations.close()
        self.legacy.close()
        from ..external_policy import ExternalCleanupPending
        try:
            self.sessions.close()
        except ExternalCleanupPending:
            pass  # The run/validation caller retains its capacity lease.
        self.registry.close()

    def finish_external_cleanup(self):
        self.cleanup.close()
