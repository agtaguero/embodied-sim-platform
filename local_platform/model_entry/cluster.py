"""Managed external policy hosts live inside their complete task allocation."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from local_platform.cluster_execution.artifacts import canonical, digest, file_identity, ordinary, relative
from local_platform.cluster_execution.models import AttemptFenced

HANDLER = 'service.external_validation'
ADMISSION_SCHEMA = 'cluster-external-admission.v1'


def consumer_identity(cluster):
    from local_platform.model_entry.control import consumer_identity as code_identity
    profiles = {key: profile.sha256 for key, profile in cluster.executor.configuration.profiles.items()
                if profile.external_host is not None}
    return digest({'schema': 'cluster-external-consumer.v1', 'code': code_identity(),
                   'profiles': profiles, 'routes': cluster.executor.configuration.routes})


def route_for(cluster, deployment_id):
    route = 'external_model_validation.' + deployment_id
    return route if route in cluster.executor.configuration.routes else 'external_model_validation'


@contextmanager
def managed_host(context, settings):
    """Start the image-owned host; model RPC remains loopback within this Pod."""
    from local_platform.cluster_execution.pod import child_environment
    from local_platform.cluster_execution.session import reap
    from local_platform.external_policy.protocol import write_private, read_private
    if not isinstance(settings, dict) or set(settings) - {'config_path', 'python'} or 'config_path' not in settings:
        raise ValueError('Managed external models require an administrator image configuration')
    relative(settings['config_path'])
    config_path = ordinary(context.runtime_root, settings['config_path'])
    if config_path.stat().st_size > 1024**2:
        raise ValueError('Managed host image configuration exceeds its byte budget')
    config_identity = file_identity(config_path)
    config = json.loads(config_path.read_bytes())
    private = context.output / '.managed-model-private'
    private.mkdir(mode=0o700)
    state = private / 'state'
    auth_env = 'SIM_PLATFORM_MANAGED_MODEL_TOKEN'
    token = secrets.token_urlsafe(32)
    # These lifecycle fields belong to this one task, never a saved workstation
    # endpoint, shared host state directory, or a client request.
    config.update(state_directory=str(state), auth_env=auth_env, port=0,
                  max_active_sessions=1, working_directory=str(context.runtime_root))
    python = sys.executable
    if settings.get('python'):
        relative(settings['python'])
        python = str(context.runtime_root / settings['python'])
        if not Path(python).is_file():
            raise ValueError('Managed model interpreter is absent from its image')
    write_private(private / 'host.json', config)
    ready = private / 'ready.json'
    environment = child_environment(context.environment)
    environment[auth_env] = token
    process = None
    guard_stop = threading.Event()
    guard = None
    log_path = context.output / 'managed-model.log'
    previous = os.environ.get(auth_env)
    os.environ[auth_env] = token  # One worker process owns one Pod attempt.
    try:
        with log_path.open('xb') as log:
            context.check()
            process = subprocess.Popen([python, '-u', '-m', 'local_platform.external_policy.host',
                '--config', str(private / 'host.json'), '--ready-file', str(ready)],
                cwd=context.runtime_root, env=environment, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            while not ready.exists():
                context.check()
                if log_path.stat().st_size > context.log_bytes:
                    raise RuntimeError('Managed model host log budget exceeded')
                if process.poll() is not None:
                    raise RuntimeError('Managed model host exited before readiness')
                time.sleep(.05)
            value = read_private(ready)
            if value.get('pid') != process.pid or not value.get('host_epoch'):
                raise AttemptFenced('Managed model host readiness has a different process identity')
            from local_platform.external_policy.protocol import endpoint_parts
            endpoint_parts(value['endpoint'])
            if file_identity(config_path) != config_identity:
                raise AttemptFenced('Managed model image configuration changed during startup')
            def monitor():
                while not guard_stop.wait(.1):
                    try:
                        exceeded = log_path.stat().st_size > context.log_bytes
                    except OSError:
                        exceeded = True
                    if exceeded:
                        context.stop.set()
                        return
            guard = threading.Thread(target=monitor, daemon=True, name='managed-model-log-budget')
            guard.start()
            yield value['endpoint'], auth_env
            context.check()
            if file_identity(config_path) != config_identity:
                raise AttemptFenced('Managed model image configuration changed during execution')
    finally:
        guard_stop.set()
        if guard is not None:
            guard.join(timeout=2)
        try:
            reap(process)
        finally:
            if previous is None:
                os.environ.pop(auth_env, None)
            else:
                os.environ[auth_env] = previous
            # Session credentials and private adapter configuration are never
            # promoted as artifacts. Descendant reclamation is checked by worker.
            shutil.rmtree(private)


def run_validation(invocation, context):
    from local_platform.external_policy import ExternalSessions
    from local_platform.model_entry.validation import ExternalValidations
    from local_platform.model_entry.control import consumer_identity as code_identity
    if set(invocation) != {'projection_file', 'fixture', 'settings'}:
        raise ValueError('External validation requires a newly frozen managed projection')
    projection = json.loads(Path(invocation['projection_file']).read_bytes())
    if projection.get('schema') != 'cluster-external-validation.v1':
        raise ValueError('Unsupported managed validation projection')
    if projection.get('consumer_code_sha256') != code_identity():
        raise ValueError('Managed model image has a different protocol consumer implementation')
    model, job = projection['model'], projection['job']
    if job['id'] != context.envelope['run_id']:
        raise AttemptFenced('Managed validation job differs from this attempt')
    fixture = Path(invocation['fixture'])
    previous = os.environ.get('SIM_PLATFORM_MODEL_VALIDATION_FIXTURE')
    os.environ['SIM_PLATFORM_MODEL_VALIDATION_FIXTURE'] = str(fixture)
    session_directory = context.output / '.managed-sessions-private'
    try:
        with managed_host(context, invocation['settings']) as (endpoint, auth_env):
            # The old deployment record identifies the user's selected model
            # configuration only. No connection is made to its old host address.
            deployment = {**projection['deployment'], 'endpoint_url': endpoint, 'auth_env_var': auth_env}
            registry = SimpleNamespace(get_version=lambda identifier: model,
                                       get_deployment=lambda identifier: deployment)
            probe = SimpleNamespace(registry=registry, sessions=ExternalSessions(session_directory))
            report, checks = ExternalValidations._probe(probe, job, context.cancelled)
        context.check()
        return {'status': 'succeeded', 'cleanup_complete': True, 'report': report, 'checks': checks,
                'managed_deployment': {'schema': 'cluster-managed-model.v1',
                    'image_digest': context.envelope['image_digest'],
                    'profile_sha256': context.envelope['profile_sha256'],
                    'deployment_id': job['deployment_id'], 'workstation_endpoint_used': False}}
    finally:
        if previous is None:
            os.environ.pop('SIM_PLATFORM_MODEL_VALIDATION_FIXTURE', None)
        else:
            os.environ['SIM_PLATFORM_MODEL_VALIDATION_FIXTURE'] = previous
        if session_directory.exists():
            shutil.rmtree(session_directory)


def execute_validation(service, identifier):
    from local_platform.model_entry.control import ROOT, consumer_identity as code_identity
    from local_platform.native.serde import now
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    cluster = service.capacity.cluster_execution
    value = service.get(identifier)
    cancelled = lambda: service.stop.is_set() or service.get(identifier)['status'] == 'CANCELLED'
    try:
        route = route_for(cluster, value['deployment_id'])
        profile = cluster.profile_for(HANDLER, route=route)
        if profile.external_host is None:
            raise ValueError('请先配置托管外部模型的固定镜像及 external_host 启动配置')
        if value['consumer_runtime_identity'] != consumer_identity(cluster):
            raise ValueError('托管模型镜像或协议客户端身份已改变，请重新提交检查')
        model = service.registry.get_version(value['version_id'])
        deployment = service.registry.get_deployment(value['deployment_id'])
        fixture = Path(os.environ.get('SIM_PLATFORM_MODEL_VALIDATION_FIXTURE',
                                     str(ROOT / '.local-data/vla-fixtures/libero10-task0-init0.npz')))
        if fixture.stat().st_size > 16 * 1024**2 or fixture.with_suffix('.json').stat().st_size > 65536:
            raise ValueError('模型验证输入超过限制')
        projection = {'schema': 'cluster-external-validation.v1', 'job': value,
                      'model': model, 'deployment': deployment, 'consumer_code_sha256': code_identity()}
        inputs = {'fixture.npz': fixture, 'fixture.json': fixture.with_suffix('.json'),
                  'projection.json': canonical(projection)}
        with service.lock:
            if cancelled():
                return
            value.update(status='RUNNING', started_at=now())
            service._save(value)
        handle = RemoteWorkerRunner(cluster).begin('external_model_validation', identifier, HANDLER,
            {'projection_file': {'$input': 'projection.json'}, 'fixture': {'$input': 'fixture.npz'}},
            inputs=inputs, route=route)
        with service.lock:
            value = service.get(identifier)
            value['cluster_attempt_id'] = handle.attempt_id
            service.remote_handles[identifier] = handle
            service._save(value)
        verified = handle.wait(cancelled=cancelled)
        with verified:
            with service.lock:
                verified.assert_current()
                if cancelled() or consumer_identity(cluster) != value['consumer_runtime_identity']:
                    raise AttemptFenced('托管验证已取消或执行身份改变')
                result = verified.result
                expected = {'image_digest': profile.image, 'profile_sha256': profile.sha256,
                            'deployment_id': value['deployment_id'], 'workstation_endpoint_used': False}
                if any(result.get('managed_deployment', {}).get(key) != item for key, item in expected.items()):
                    raise AttemptFenced('Managed model result belongs to another deployment')
                cluster.external_models.register(verified, model, deployment, value, result)
                recorded = service.registry.record_validation(value['version_id'], value['deployment_id'],
                    consumer_runtime_identity=value['consumer_runtime_identity'], passed=True, checks=result['checks'])
                value.update(status='PASSED', finished_at=now(), report=result['report'], validation=recorded,
                             managed_deployment=result['managed_deployment'])
                service._save(value)
        handle.cleanup_inputs()
        with service.lock:
            service.remote_handles.pop(identifier, None)
    except Exception as exc:
        with service.lock:
            current = service.get(identifier)
            if current['status'] in {'PASSED', 'CANCELLED', 'INTERRUPTED'}:
                return
            error = str(exc)[:1800]
            current.update(status='CANCELLED' if cancelled() else 'FAILED', finished_at=now(), error=error)
            if current['status'] == 'FAILED':
                cluster.executor.store.revoke_external_validation(current['version_id'], current['deployment_id'])
                current['validation'] = service.registry.record_validation(current['version_id'], current['deployment_id'],
                    consumer_runtime_identity=current['consumer_runtime_identity'], passed=False,
                    checks={'protocol_io': False}, error=error)
            service._save(current)
    finally:
        with service.lock:
            handle = service.remote_handles.get(identifier)
        if handle is not None and handle.attempt['cleanup_complete']:
            handle.cleanup_inputs()
            with service.lock:
                service.remote_handles.pop(identifier, None)


class ClusterExternalModels:
    def __init__(self, cluster):
        self.cluster, self.registry = cluster, None
        self.root = cluster.executor.store.directory / 'cluster-external-models'
        missing = []
        for directory in (self.root, *self.root.parents):
            if directory.is_dir():
                break
            missing.append(directory)
        for directory in reversed(missing):
            directory.mkdir(mode=0o700, exist_ok=True)

    def attach_registry(self, registry):
        self.registry = registry

    def consumer_identity(self):
        return consumer_identity(self.cluster)

    def route_for(self, deployment_id):
        return route_for(self.cluster, deployment_id)

    def execute_validation(self, service, identifier):
        return execute_validation(service, identifier)

    def _path(self, model_id, deployment_id):
        from local_platform.cluster_execution.models import identifier
        identifier(model_id); identifier(deployment_id)
        return self.root / (model_id + '.' + deployment_id + '.json')

    def register(self, verified, model, deployment, job, result):
        verified.assert_current()
        proof = {'schema': ADMISSION_SCHEMA, 'model': model, 'deployment': deployment,
                 'consumer_runtime_identity': job['consumer_runtime_identity'],
                 'managed_deployment': result['managed_deployment'],
                 'report': result['report'], 'checks': result['checks'],
                 'source_attempt_id': verified.attempt['attempt_id']}
        proof['proof_sha256'] = digest(proof)
        _verify_projection(proof, image=verified.attempt['envelope']['image_digest'],
                           profile=verified.attempt['envelope']['profile_sha256'])
        path = self._path(model['id'], deployment['id'])
        from local_platform.native.serde import atomic_private_json
        atomic_private_json(path, proof)
        self.cluster.executor.store.record_external_validation(verified.attempt['attempt_id'],
            model['id'], deployment['id'], proof['proof_sha256'])

    def projection(self, model_id, profile):
        if self.registry is None:
            raise RuntimeError('Managed model registry is not attached')
        current = self.registry.model(model_id, consumer_runtime_identity=self.consumer_identity())
        if current['status'] != 'READY':
            raise ValueError('目标镜像的外部模型尚未通过托管观测动作验证')
        deployment = current['deployment']
        path = self._path(model_id, deployment['id'])
        if path.stat().st_size > 4 * 1024**2:
            raise ValueError('Managed model proof exceeds its byte budget')
        proof = json.loads(path.read_bytes())
        _verify_projection(proof, image=profile.image, profile=profile.sha256)
        if (proof['consumer_runtime_identity'] != self.consumer_identity()
                or proof['model']['content_sha256'] != self.registry.get_version(model_id)['content_sha256']
                or proof['deployment']['content_sha256'] != deployment['content_sha256']):
            raise AttemptFenced('Managed model or deployment changed after qualification')
        self.cluster.executor.store.verify_external_validation(model_id, deployment['id'], proof['proof_sha256'],
            profile_sha256=profile.sha256, image_digest=profile.image)
        return proof


def _verify_projection(proof, *, image, profile):
    if (not isinstance(proof, dict) or proof.get('schema') != ADMISSION_SCHEMA
            or proof.get('proof_sha256') != digest({key: value for key, value in proof.items() if key != 'proof_sha256'})
            or proof.get('managed_deployment', {}).get('image_digest') != image
            or proof.get('managed_deployment', {}).get('profile_sha256') != profile
            or proof.get('report', {}).get('session_released') is not True
            or not proof.get('checks') or not all(value is True for value in proof['checks'].values())):
        raise AttemptFenced('External model lacks a valid target-image protocol admission')


class _ExternalProjection:
    def __init__(self, proof, context, endpoint, auth_env, session_directory):
        from local_platform.external_policy import ExternalSessions
        self.proof, self.context = proof, context
        self.endpoint, self.auth_env = endpoint, auth_env
        self.sessions = ExternalSessions(session_directory)

    def model(self, identifier):
        if identifier != self.proof['model']['id']:
            raise ValueError('A Pod may access only its selected managed model')
        model = self.proof['model']
        return {**model, 'status': 'READY', 'model_kind': 'external_policy_v2',
                'weights_sha256': model['descriptor']['weights_sha256'],
                'deployment': self.proof['deployment'],
                'validation': {'id': self.proof['proof_sha256'], 'passed': True}}

    def evaluation_binding(self, identifier, task_id=None, init_state_index=0, episodes=1):
        # Reuse the established immutable descriptor/protocol binding. Ephemeral
        # host ports never enter that identity, so a new Pod can reproduce it.
        from local_platform.model_entry.control import VersionedModels
        facade = SimpleNamespace(model=self.model,
                                 current_identity=lambda: self.proof['consumer_runtime_identity'])
        value = VersionedModels.evaluation_binding(facade, identifier, task_id, init_state_index, episodes)
        value['runtime']['deployment'] = 'kubernetes_managed_external_v1'
        value['runtime']['image_digest'] = self.context.envelope['image_digest']
        value['runtime']['profile_sha256'] = self.context.envelope['profile_sha256']
        return value

    def policy_config(self, run):
        from local_platform.model_entry.control import external_config
        from local_platform.integration import verify_binding
        fixed = run['execution_binding']['policy']
        fresh = self.evaluation_binding(fixed['model_id'])
        for key in ('model_id', 'model_manifest_sha256', 'weights_sha256', 'runtime',
                    'model_version', 'deployment', 'validation_id'):
            if fresh.get(key) != fixed.get(key):
                raise AttemptFenced('Managed model policy differs from its frozen admission')
        model = self.model(fixed['model_id'])
        deployment = {**model['deployment'], 'endpoint_url': self.endpoint, 'auth_env_var': self.auth_env}
        scope = {'project_id': 'local-default', 'run_id': run['id'],
                 'attempt_id': self.context.envelope['attempt_id'], 'shard_id': 'shard-0',
                 'policy_epoch': run['_policy_epoch']}
        integration = verify_binding(fixed["integration_plan"])
        config = external_config(model, deployment, scope, integration, fixed['protocol'])
        config.update(model_identity=fixed, validation=model['validation'])
        return config


@contextmanager
def evaluation_projection(path, context):
    path = Path(path)
    if path.stat().st_size > 4 * 1024**2:
        raise ValueError('Managed model projection exceeds its byte budget')
    proof = json.loads(path.read_bytes())
    _verify_projection(proof, image=context.envelope['image_digest'], profile=context.envelope['profile_sha256'])
    authorization = {'model_id': proof['model']['id'], 'deployment_id': proof['deployment']['id'],
                     'proof_sha256': proof['proof_sha256']}
    # A request body cannot invent its own PASSED model. The controller ledger
    # must attest that this digest came from a completed managed validation Pod.
    context.control.call('heartbeat', evidence={'external_validation': authorization})
    settings = context.envelope['payload']['invocation'].get('external_settings')
    private = context.output / '.evaluation-sessions-private'
    try:
        with managed_host(context, settings) as (endpoint, auth_env):
            from local_platform.external_policy import ExternalControlClient
            actual = ExternalControlClient(endpoint, auth_env).describe_model()
            if actual != proof['model']['descriptor']:
                raise AttemptFenced('Managed host model descriptor changed since its protocol validation')
            yield _ExternalProjection(proof, context, endpoint, auth_env, private)
    finally:
        if private.exists():
            shutil.rmtree(private)
