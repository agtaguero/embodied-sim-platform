"""Exact dynamic-door admission and publication dispatch."""
import copy
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

from local_platform.generation import catalog
from local_platform.generation_control import service as service_module
from local_platform.generation import robocasa_mimicgen_multi_door_runtime as runtime
from local_platform.generation import robocasa_mimicgen_multi_door_lineage as lineage
from local_platform.data_assets.dataset import atomic_json, read_episode, write_episode
from local_platform.generation_control.service import GenerationService
from tests.generation.test_robocasa_mimicgen_multi_door_lineage import bound_plan, episode


@pytest.fixture(params=['CloseCabinet', 'CloseFridge'])
def dynamic_service(request, tmp_path, monkeypatch, robocasa_mimicgen_multi_door_lineage_frozen_dynamic_bindings, execution_capacity):
    spec = bound_plan(request.param)
    recipe = spec['recipe']
    recipe.update(available=True, release='1.0.0', identity_sha256='unit-identity',
                  execution=dict(python=sys.executable, **spec['execution']))
    monkeypatch.setattr(service_module, 'code_identity', lambda: 'unit-worker')
    manager = SimpleNamespace(directory=tmp_path/'data', compute_lock=execution_capacity)
    return GenerationService(manager, lambda: [copy.deepcopy(recipe)]), recipe


def make_plan(fixture, **changes):
    service, recipe = fixture
    return service.create_plan(dict(recipe_id=recipe['id'], target_episodes=1,
                                    max_candidates=20, seed=42, **changes))


def test_dynamic_pool_routes_and_reserves_unselected_sources(dynamic_service):
    service, recipe = dynamic_service
    assert service_module._official_mimicgen_lineage(recipe) is lineage
    ready = make_plan(dynamic_service)
    assert ready['status'] == 'READY' and 'source' not in ready
    with pytest.raises(HTTPException):
        make_plan(dynamic_service, source_dataset_id='user-data')
    owner = lineage.families(ready)['source_families']['episode_000009']
    atomic_json(service.root/'source-families.json', {owner: 'DEV'})
    assert make_plan(dynamic_service)['status'] == 'BLOCKED'
    with pytest.raises(HTTPException):
        service.submit(ready['id'])


@pytest.mark.parametrize('forged', [False, True])
def test_publication_rechecks_actual_dynamic_trace(dynamic_service, forged):
    service, _ = dynamic_service
    ready = make_plan(dynamic_service)
    job = service.submit(ready['id'])
    directory = service._job_dir(job['id'])
    metadata = episode(ready)
    steps = metadata['quality']['steps']
    arrays = dict(obs__qpos=np.zeros((steps+1, 2)), command__environment_action=np.ones((steps, 2)),
        rewards=np.ones(steps), terminated=np.asarray([False]*(steps-1)+[True]),
        truncated=np.zeros(steps, bool), sim_time_ns=np.arange(steps+1, dtype=np.int64)*10)
    metadata.update(source_family_id='worker-family', profile={'command_fields': {'environment_action': {'units': 'normalized'}}})
    metadata['quality'].update(accepted=True, native_success=True)
    if forged: metadata['provenance']['dynamic_stage_trace'][2]['skipped'] = False
    path = write_episode(directory, 'candidate-000000', arrays, metadata)
    atomic_json(directory/'candidates.json', [dict(candidate_id='candidate-000000', index=0,
        seed=42, status='accepted', episode_path=path)])
    if forged:
        with pytest.raises(ValueError): service._publish_job(job['id'], ready)
        assert not service.list_datasets()['items']
        return
    published = service._publish_job(job['id'], ready)
    family = lineage.families(ready)
    result, _ = read_episode(service.dataset_directory(published['id']), published['episodes'][0]['path'])
    assert result['source_family_id'] == family['pool_family']
    assert all(service._families()[owner] == 'TRAIN'
               for owner in [family['pool_family'], *family['source_families'].values()])


def test_catalog_admission_dispatches_only_exact_dynamic_tasks(monkeypatch):
    keys = {f'robocasa.{task}.mimicgen.v1' for task in runtime.TASK_PROVIDERS}
    calls, evidence = [], {}
    monkeypatch.setattr(catalog, '_runtime', lambda *a: dict(available=True, reason='',
        versions={'mimicgen': 'fixed', 'robomimic': 'fixed'}, python='/test/python'))
    def binding(root, task):
        calls.append(task)
        return dict(task_id=task, mimicgen_input={'selected_episodes': [{}]*10})
    monkeypatch.setattr(runtime, 'execution_binding', binding)
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    def items(): return {v['task_id']: v for v in catalog.get_catalog(recipe_ids=keys)['items']}
    initial = items()
    assert set(calls) == set(runtime.TASK_PROVIDERS)
    assert not any(v['available'] for v in initial.values())
    selected = initial['CloseCabinet']
    from local_platform.generation.acceptance import admission_evidence_fields
    evidence[selected['id']] = dict(identity_sha256=selected['identity_sha256'],
        accepted_episodes=1, **admission_evidence_fields(1, shortfall_reason='candidate_budget'))
    current = items()
    assert current['CloseCabinet']['available'] and not current['CloseFridge']['available']
    evidence[selected['id']]['identity_sha256'] = initial['CloseFridge']['identity_sha256']
    assert not any(v['available'] for v in items().values())
