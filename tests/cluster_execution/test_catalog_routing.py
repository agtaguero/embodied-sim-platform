from types import SimpleNamespace
import threading

import pytest

from local_platform.generation_control import cluster_catalog as catalog
from local_platform.cluster_execution.models import AttemptFenced


def setup_catalog(tmp_path, monkeypatch, *, changed=False):
    from local_platform.generation import catalog as recipes
    declared = [{'id': name, 'provider': provider, 'task_id': name, 'benchmark_id': 'libero',
                 'method': 'SOURCE_REPLAY'} for name, provider in [('one', 'a'), ('two', 'b'), ('three', 'c')]]
    profiles = {name: SimpleNamespace(id=name, sha256=name + '-sha', image=name + '-image') for name in ('first', 'second')}
    routes = {'generation.a': 'first', 'generation.b': 'first', 'generation.c': 'second'}
    cluster = SimpleNamespace(executor=SimpleNamespace(configuration=SimpleNamespace(profiles=profiles, routes=routes)))
    cluster.profile_for = lambda handler, *, route: profiles[routes[route]]
    service = SimpleNamespace(manager=SimpleNamespace(directory=tmp_path, cluster_execution=cluster), stop=threading.Event())
    monkeypatch.setattr(recipes, 'recipe_definitions', lambda: [(row, None) for row in declared])
    monkeypatch.setattr(recipes, 'ACTIVE_BENCHMARKS', ['libero'])
    monkeypatch.setattr(recipes, 'manifest', lambda _: {'tasks': declared})
    monkeypatch.setattr('local_platform.generation.native_validation.read_evidence', lambda *a: None)
    calls = []
    class Runner:
        def __init__(self, actual):
            assert actual is cluster
        def run(self, scope, identifier, handler, invocation, *, route, cancelled):
            assert scope == 'generation_catalog' and handler == 'generation.catalog'
            assert not cancelled()
            profile = cluster.profile_for(handler, route=route)
            calls.append((profile.id, invocation['recipe_ids']))
            value = {'cluster': {'image_digest': 'changed' if changed else profile.image, 'profile_sha256': profile.sha256},
                     'worker_code_sha256': 'worker-sha', 'catalog': {'items': [
                         {**row, 'identity_sha256': row['id'] + '-identity', 'dependencies_ready': True,
                          'available': True, 'validation_evidence': {'old_image': True}}
                         for row in declared if row['id'] in invocation['recipe_ids']]}}
            return SimpleNamespace(result=value, assert_current=lambda: None,
                                   handle=SimpleNamespace(cleanup_inputs=lambda: None))
    monkeypatch.setattr(catalog, 'RemoteWorkerRunner', Runner)
    return service, calls


def test_catalog_groups_images_and_never_reuses_old_image_admission(tmp_path, monkeypatch):
    service, calls = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    result = reader.load(None, None)
    assert calls == [('first', ['one', 'two']), ('second', ['three'])]
    assert all(not row['available'] and row['validation_evidence'] is None for row in result['items'])
    assert result['coverage'][0]['validated_source_replay_tasks'] == 0
    reader.close()
    with pytest.raises(RuntimeError, match='closed'):
        reader.load(None, None)


def test_catalog_rejects_changed_image_result(tmp_path, monkeypatch):
    service, _ = setup_catalog(tmp_path, monkeypatch, changed=True)
    with pytest.raises(AttemptFenced):
        catalog.ClusterCatalogReader(service).load(None, None)


def test_cloud_display_does_not_start_workstation_scan(tmp_path, monkeypatch):
    from local_platform.generation_control.display import DisplayGenerationService, CatalogProcessLoader
    service, _ = setup_catalog(tmp_path, monkeypatch)
    def forbidden(*_args, **_kwargs):
        raise AssertionError('A cloud display cannot inspect workstation installations')
    monkeypatch.setattr(CatalogProcessLoader, 'load', forbidden)
    display = DisplayGenerationService(service.manager, forbidden)
    result = display.catalog()
    assert len(result['items']) == 3
    assert display._cloud_display
    display._strict_reads.close()
    display.display.close()
