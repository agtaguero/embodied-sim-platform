"""Portable fixed-instance orchestration with fabricated domain evidence only."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.cluster_execution.artifacts import canonical, digest, file_identity
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.resource_evaluation import cluster as adapter
from local_platform.resource_evaluation.service import ResourceEvaluationService
from tests.resources.test_resource_evaluation_service import evidence

pytest_plugins = ['tests.resources.test_resource_evaluation_service']


def cloud(setup, monkeypatch):
    service, manager, _, _, _, execution, fixed = setup
    identity = {'profile_id': 'resource', 'profile_sha256': 'd' * 64, 'image_digest': 'example/runtime@sha256:' + 'e' * 64}
    target = {**deepcopy(execution), 'python': '/image/bin/python3', 'cluster': identity}
    target.pop('resource_inputs_root')
    policy = {**deepcopy(fixed), 'runtime': {'python': '/image/policy/bin/python3'}}
    receipt = {'attempt_id': 'preflight-1', 'result_sha256': 'f' * 64, 'qualification_sha256': 'a' * 64}
    store = SimpleNamespace(get=lambda _: {'state': 'succeeded', 'cleanup_complete': True,
                                          'result_sha256': receipt['result_sha256']}, list=lambda: [])
    profile = SimpleNamespace(id=identity['profile_id'], sha256=identity['profile_sha256'], image=identity['image_digest'])
    manager.cluster_execution = SimpleNamespace(executor=SimpleNamespace(store=store), profile_for=lambda *a, **kw: profile,
                                                profile_for_model=lambda *a: profile,
                                                model_qualifications=SimpleNamespace(binding=lambda *_: {}))
    monkeypatch.setattr(adapter, 'freeze_execution', lambda *_: (deepcopy(target), deepcopy(policy), receipt))
    def retained(_service, model_id, saved):
        assert saved == receipt and model_id == policy['model_id']
        return deepcopy(target), deepcopy(policy), receipt
    monkeypatch.setattr(adapter, 'verify_execution', retained)
    monkeypatch.setattr(manager.models, 'evaluation_binding', lambda *_: pytest.fail('Cloud plans cannot use host model identity'))
    return target, policy


def test_new_cloud_plan_freezes_target_runtime_model_and_keeps_resource_pin(setup, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    old = service.create_plan(request)
    target, policy = cloud(setup, monkeypatch)
    with pytest.raises(HTTPException, match='本机历史'):
        service.execute_plan(old['id'])
    public = service.create_plan(request)
    plan = service._load(public['id'])
    assert plan['execution'] == target
    binding = plan['_members'][0]['execution_binding']
    assert binding['python'] == '/image/bin/python3'
    assert binding['policy']['runtime'] == policy['runtime']
    assert binding['cluster'] == target['cluster']
    run_id = service.execute_plan(public['id'])['run_ids'][0]
    service.bindings._verify_pin('resource_evaluation_run', run_id, binding['resource_binding'])
    assert manager.compute_lock.snapshot()['active_count'] == 0
    target['versions']['mujoco'] = 'changed'
    monkeypatch.setattr(adapter, 'freeze_execution', lambda *_: pytest.fail('Run preparation must reuse its sealed receipt'))
    with pytest.raises(HTTPException, match='身份变化'):
        service.prepare_run(run_id)


def test_readonly_projection_checks_exact_content_and_rechecks_after_use(tmp_path):
    root = tmp_path / 'inputs'
    root.mkdir()
    asset = root / 'robot.xml'
    asset.write_text('frozen model')
    value = {'files': [{'path': asset.name, **file_identity(asset)}]}
    binding = {**value, 'identity_sha256': digest(value)}
    context = SimpleNamespace(envelope={'run_id': 'case-1'}, check=lambda: None)
    leases = adapter.ReadonlyInputs(root, binding, context)
    with leases.prepare(binding, 'case-1') as projected:
        assert projected == {'directory': str(root), 'pass_fds': ()}
    (root / 'undeclared').write_text('extra')
    with pytest.raises(ValueError, match='undeclared'):
        with leases.prepare(binding, 'case-1'):
            pass
    (root / 'undeclared').unlink()
    with pytest.raises(ValueError, match='content'):
        with leases.prepare(binding, 'case-1'):
            asset.write_text('changed')
    with pytest.raises(AttemptFenced):
        with leases.prepare(binding, 'other'):
            pass


@pytest.mark.parametrize('cancel_before_publication', [False, True])
def test_existing_manager_routes_resource_case_to_sealed_remote_artifacts(setup, monkeypatch, tmp_path,
                                                                          cancel_before_publication):
    service, manager, _, _, request, _, _ = setup
    cloud(setup, monkeypatch)
    fixture = tmp_path / 'worker-domain-output'
    raw, run = evidence(service, manager, request, fixture)
    remote_root = tmp_path / 'remote'
    private = remote_root / 'runs' / run['id']
    private.mkdir(parents=True)
    (private / 'result.json').write_bytes(canonical(raw))
    (private / 'policy-actions.jsonl').write_bytes((fixture / 'policy-actions.jsonl').read_bytes())
    copied, staged, cleanup, closed = [], [], [], []
    handle = SimpleNamespace(attempt_id='remote-1', attempt={'cleanup_complete': True},
                             cleanup_inputs=lambda: cleanup.append(True), cancel=lambda: None)
    prefix = 'runs/' + run['id'] + '/'
    verified = SimpleNamespace(directory=remote_root, result={'run': {'status': 'succeeded'}},
        manifest={'files': [{'path': prefix + name} for name in ('result.json', 'policy-actions.jsonl')]},
        json=lambda name, **_: json.loads((remote_root / name).read_bytes()), assert_current=lambda: None,
        path=lambda name, **_: remote_root / name, close=lambda: closed.append(True))
    def copy(name, destination):
        copied.append(name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((remote_root / name).read_bytes())
    verified.copy_file = copy
    handle.wait = lambda **_: verified
    class Runner:
        def __init__(self, _cluster):
            pass
        def begin(self, scope, run_id, handler, invocation, *, inputs, route, profile):
            assert scope == route == adapter.ROUTE and handler == adapter.HANDLER
            assert profile.id == 'resource'
            assert invocation['resource_inputs'] == {'$input': 'assets'}
            document = json.loads(inputs['run.json'])
            assert document['schema'] == 'cluster-resource-evaluation-invocation.v1'
            assert document['run']['execution_binding']['python'] == '/image/bin/python3'
            for name, path in inputs.items():
                if name.startswith('assets/'):
                    assert Path(path).is_file()
                    staged.append(name)
            return handle
    monkeypatch.setattr('local_platform.cluster_execution.runner.RemoteWorkerRunner', Runner)
    monkeypatch.setattr(manager.compute_lock, 'claim', lambda *a, **kw: pytest.fail('Cloud execution cannot claim host CPU/GPU'))
    monkeypatch.setattr(manager, 'policy_session', lambda *_: pytest.fail('Policy must start in the Pod'))
    monkeypatch.setattr('local_platform.resource_evaluation.service.SupervisedProcess', lambda *a, **kw: pytest.fail('No host worker'))
    if cancel_before_publication:
        validate = service.validate_result
        def cancelled(value, selected, directory, **options):
            result = validate(value, selected, directory, **options)
            manager.cancel(run['id'])
            return result
        monkeypatch.setattr(service, 'validate_result', cancelled)
        with pytest.raises(AttemptFenced, match='cancelled'):
            manager.execute(run['id'])
        assert manager.store.get(run['id'])['status'] == 'cancelled'
        assert not copied
    else:
        manager.execute(run['id'])
        result = manager.store.get(run['id'])
        assert result['status'] == 'succeeded'
        assert result['result']['episodes'][0]['outcome'] == 'TASK_FAILURE'
        assert len(copied) == 2
    assert staged and cleanup == [True] and closed == [True]


def test_pod_adapter_uses_shared_policy_manager_and_removes_private_tokens(setup, monkeypatch, tmp_path):
    service, manager, _, _, request, _, _ = setup
    target, policy = cloud(setup, monkeypatch)
    plan = service.create_plan(request)
    run_id = service.execute_plan(plan['id'])['run_ids'][0]
    run = manager.store.get(run_id, private=True)
    root = tmp_path / 'projected'
    with service.bindings.leases.prepare(run['execution_binding']['resource_binding'], run_id) as local:
        from shutil import copytree
        copytree(local['directory'], root)
    output = tmp_path / 'pod-output'
    output.mkdir()
    context = SimpleNamespace(output=output, envelope={'run_id': run_id, 'deadline_seconds': 7200, **target['cluster']},
                              check=lambda: None)
    document = {'schema': 'cluster-resource-evaluation-invocation.v1', 'cluster': target['cluster'], 'run': run}
    document_path = tmp_path / 'invocation.json'
    document_path.write_bytes(canonical(document))
    calls = []
    pod = SimpleNamespace(store=SimpleNamespace(get=lambda _: {'status': 'succeeded', 'result': {'fake': True}}),
        models=SimpleNamespace(evaluation_binding=lambda _: policy), processes={}, policy_processes={})
    @contextmanager
    def policy_session(identifier):
        calls.append(('policy', identifier))
        yield 'private-policy.json'
    pod.policy_session = policy_session
    monkeypatch.setattr('local_platform.runs.cluster.manager_projection', lambda *a: pod)
    monkeypatch.setattr(adapter, '_target_execution', lambda _: target)
    def execute(projected_service, identifier, config):
        assert projected_service.manager is pod and config == 'private-policy.json'
        with projected_service.bindings.leases.prepare(run['execution_binding']['resource_binding'], identifier) as inputs:
            assert inputs['directory'] == str(root)
        private = output / 'runs' / identifier
        private.mkdir(parents=True)
        for name in ('request-private.json', 'policy-private.json', 'policy-client-private.json', 'policy-ready-private.json'):
            (private / name).write_text('bearer secret')
        calls.append(('environment', identifier))
    monkeypatch.setattr(ResourceEvaluationService, 'execute_environment', execute)
    result = adapter.run_resource({'document': str(document_path), 'qualification_file': 'proof', 'resource_inputs': str(root)}, context)
    assert result['status'] == 'succeeded'
    assert calls == [('policy', run_id), ('environment', run_id)]
    assert not list((output / 'runs' / run_id).glob('*private.json'))
