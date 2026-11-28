"""Controller race and admission tests; fabricated workers grant no model evidence."""
import json
from types import SimpleNamespace

import pytest

from local_platform.model_entry import cluster as external_models
from local_platform.cluster_execution.models import ClusterExecutionError
from local_platform.model_entry.validation import ExternalValidations
from local_platform.model_registry import Registry
from tests.models.test_model_registry import registered, deployment, passed, RUNTIME


def test_external_model_directory_in_a_new_data_root(tmp_path):
    root = tmp_path / 'new-data-root' / 'store'
    cluster = SimpleNamespace(executor=SimpleNamespace(store=SimpleNamespace(directory=root)))
    adapter = external_models.ClusterExternalModels(cluster)
    assert adapter.root == root / 'cluster-external-models'
    assert all(folder.stat().st_mode & 0o777 == 0o700 for folder in (root, root.parent))
    assert adapter.root.is_dir() and adapter.root.stat().st_mode & 0o777 == 0o700


@pytest.fixture
def control(tmp_path, monkeypatch):
    registry = Registry(tmp_path / 'registry')
    version = registered(registry)
    selected = deployment(registry, version)
    passed(registry, version, selected)
    profile = SimpleNamespace(sha256='a' * 64, image='worker@sha256:' + 'b' * 64,
                              external_host={'config_path': 'config/model.json'})
    publications, revoked = [], []
    cluster = SimpleNamespace(executor=SimpleNamespace(configuration=SimpleNamespace(routes={}),
        store=SimpleNamespace(revoke_external_validation=lambda *a, **kw: revoked.append((a, kw)))),
        profile_for=lambda *a, **kw: profile,
        external_models=SimpleNamespace(register=lambda *a: publications.append(a)))
    service = ExternalValidations(tmp_path / 'data', registry, None,
                                 SimpleNamespace(cluster_execution=cluster), None)
    job = {'id': 'ev_fixture', 'status': 'QUEUED', 'version_id': version['id'], 'deployment_id': selected['id'],
           'consumer_runtime_identity': RUNTIME}
    with service.db:
        service.db.execute('INSERT INTO jobs VALUES(?,?,?,?)', (job['id'], None, 'c' * 64, json.dumps(job)))
    fixture = tmp_path / 'fixture.npz'
    fixture.write_bytes(b'test input')
    fixture.with_suffix('.json').write_text('{}')
    monkeypatch.setenv('SIM_PLATFORM_MODEL_VALIDATION_FIXTURE', str(fixture))
    monkeypatch.setattr(external_models, 'consumer_identity', lambda _: RUNTIME)
    monkeypatch.setattr('local_platform.model_entry.control.consumer_identity', lambda: RUNTIME)
    yield service, registry, version, profile, publications, revoked
    service.db.close()
    registry.close()


def install_runner(monkeypatch, *, on_begin=None, failure=None, result=None, reclaimed=True):
    events = []
    handle = SimpleNamespace(attempt_id='attempt-fixture', attempt={'cleanup_complete': reclaimed},
                             cancel=lambda: events.append('cancel'), cleanup_inputs=lambda: events.append('cleanup'))
    def wait(*, cancelled):
        if cancelled():
            handle.cancel()
            raise ClusterExecutionError('cancelled')
        if failure:
            raise failure
        from tests.cluster_execution.sealed_result import worker_result
        return worker_result(result, handle=SimpleNamespace(assert_current=lambda **_: None),
                             pin=SimpleNamespace(close=lambda: events.append('closed')))
    handle.wait = wait
    class Runner:
        def __init__(self, _cluster):
            pass
        def begin(self, *args, **kwargs):
            assert set(kwargs['inputs']) == {'fixture.npz', 'fixture.json', 'projection.json'}
            if on_begin:
                on_begin()
            return handle
    monkeypatch.setattr('local_platform.cluster_execution.runner.RemoteWorkerRunner', Runner)
    return handle, events


@pytest.mark.parametrize('reclaimed', [False, True])
def test_cancel_during_submit_cannot_be_overwritten_or_publish_passed(control, monkeypatch, reclaimed):
    service, registry, version, _, publications, revoked = control
    handle, events = install_runner(monkeypatch, on_begin=lambda: service.cancel('ev_fixture'), reclaimed=reclaimed)
    external_models.execute_validation(service, 'ev_fixture')
    value = service.get('ev_fixture')
    assert value['status'] == 'CANCELLED'
    assert value['cluster_attempt_id'] == handle.attempt_id
    assert not publications and not revoked and events.count('cancel') == 1
    assert ('cleanup' in events) is reclaimed
    assert bool(service.remote_handles) is (not reclaimed)
    # Cancelling a new check does not invent new positive or negative evidence.
    assert registry.list_validations(version['id'])['total'] == 1
    assert registry.model(version['id'], consumer_runtime_identity=RUNTIME)['status'] == 'READY'


def test_failed_recheck_replaces_previous_ready_with_failed_admission(control, monkeypatch):
    service, registry, version, _, publications, revoked = control
    _, events = install_runner(monkeypatch, failure=RuntimeError('managed host protocol rejected'))
    external_models.execute_validation(service, 'ev_fixture')
    value = service.get('ev_fixture')
    assert value['status'] == 'FAILED' and value['validation']['passed'] is False
    current = registry.model(version['id'], consumer_runtime_identity=RUNTIME)
    assert current['status'] == 'UNVERIFIED'
    assert current['validation']['checks'] == {'protocol_io': False}
    assert 'protocol rejected' in current['validation']['error']
    assert not publications and events == ['cleanup'] and not service.remote_handles
    assert revoked == [((version['id'], service.get('ev_fixture')['deployment_id']), {})]


@pytest.mark.parametrize('changed', ['profile_sha256', 'image_digest', 'deployment_id'])
def test_mismatched_remote_admission_identity_never_replaces_current_proof(control, monkeypatch, changed):
    service, registry, version, profile, publications, revoked = control
    identity = {'image_digest': profile.image, 'profile_sha256': profile.sha256,
                'deployment_id': service.get('ev_fixture')['deployment_id'], 'workstation_endpoint_used': False}
    identity[changed] = 'different'
    install_runner(monkeypatch, result={'managed_deployment': identity, 'checks': {'protocol_io': True}, 'report': {}})
    external_models.execute_validation(service, 'ev_fixture')
    assert service.get('ev_fixture')['status'] == 'FAILED'
    assert registry.model(version['id'], consumer_runtime_identity=RUNTIME)['status'] == 'UNVERIFIED'
    assert not publications and len(revoked) == 1
