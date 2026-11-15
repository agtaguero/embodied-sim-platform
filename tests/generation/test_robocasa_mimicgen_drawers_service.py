"""Drawer admission, official pool routing and publication contracts."""
import copy
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

from local_platform.generation import catalog
from local_platform.generation_control import service as service_module
from local_platform.generation.robocasa_mimicgen_drawers import runtime
from local_platform.generation.robocasa_mimicgen_drawers import lineage
from local_platform.data_assets.dataset import atomic_json, read_episode, write_episode
from local_platform.generation_control.service import GenerationService
from tests.generation.test_robocasa_mimicgen_drawers_lineage import bound_plan, episode
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity


@pytest.fixture(params=['OpenDrawer', 'CloseDrawer'])
def drawer(request, tmp_path, monkeypatch, execution_capacity):
    spec = bound_plan(request.param)
    recipe = spec['recipe']
    recipe.update(available=True, release='1.0.0', identity_sha256='unit-identity',
                  execution=dict(python=sys.executable, **spec['execution']))
    monkeypatch.setattr(service_module, 'code_identity', lambda: 'unit-worker')
    manager = SimpleNamespace(directory=tmp_path/'data', compute_lock=execution_capacity)
    service = GenerationService(manager, lambda: [copy.deepcopy(recipe)])
    return service, recipe


def plan(drawer, **changes):
    service, recipe = drawer
    return service.create_plan(dict(recipe_id=recipe['id'], target_episodes=1,
                                    max_candidates=20, seed=42, **changes))


def test_drawer_official_pool_routes_without_published_source(drawer):
    ready = plan(drawer)
    assert ready['status'] == 'READY' and 'source' not in ready
    assert ready['request']['max_candidates'] == 20
    with pytest.raises(HTTPException) as error:
        plan(drawer, source_dataset_id='user-data')
    assert error.value.status_code == 422
    drawer[1]['source_kind'] = 'dataset'
    assert plan(drawer)['status'] == 'BLOCKED'


def test_drawer_pool_split_checked_at_plan_and_submit(drawer):
    service, _ = drawer
    ready = plan(drawer)
    families = lineage.families(ready)
    # Even an input not selected by a particular output owns its dataset split.
    owner = families['source_families']['episode_000009']
    atomic_json(service.root/'source-families.json', {owner: 'DEV'})
    assert plan(drawer)['status'] == 'BLOCKED'
    with pytest.raises(HTTPException) as error:
        service.submit(ready['id'])
    assert error.value.status_code == 409
    assert service.list_jobs()['items'] == []


def test_drawer_cross_task_source_binding_blocks_plan(drawer):
    recipe = drawer[1]
    recipe['execution']['mimicgen_input']['task_id'] = ('CloseDrawer' if recipe['task_id']=='OpenDrawer' else 'OpenDrawer')
    assert plan(drawer)['status'] == 'BLOCKED'


@pytest.mark.parametrize('forged', [False, True])
def test_drawer_publication_checks_actual_source_keys_and_reserves_whole_pool(drawer, forged):
    service, _ = drawer
    ready = plan(drawer)
    job = service.submit(ready['id'])
    directory = service._job_dir(job['id'])
    arrays = dict(obs__qpos=np.zeros((4,2)), command__environment_action=np.ones((3,2)),
                  rewards=np.ones(3), terminated=np.array([False,False,True]),
                  truncated=np.zeros(3,bool), sim_time_ns=np.array([0,10,20,30],np.int64))
    metadata = episode(ready)
    metadata.update(source_family_id='worker-family', profile={'command_fields':{'environment_action':{'units':'normalized'}}})
    metadata['quality'].update(accepted=True, native_success=True)
    if forged: metadata['provenance']['source_demo_keys'][0] = 'demo_0'
    path = write_episode(directory,'candidate-000000',arrays,metadata)
    atomic_json(directory/'candidates.json',[dict(candidate_id='candidate-000000',index=0,seed=42,status='accepted',episode_path=path)])
    if forged:
        with pytest.raises(ValueError): service._publish_job(job['id'],ready)
        assert not service.list_datasets()['items']
        return
    published = service._publish_job(job['id'],ready)
    families = lineage.families(ready)
    assert published['status']=='READY'
    result,_=read_episode(service.dataset_directory(published['id']),published['episodes'][0]['path'])
    assert result['source_family_id']==families['pool_family']
    owners=[families['pool_family'],*families['source_families'].values()]
    assert all(service._families()[owner]=='TRAIN' for owner in owners)
    assert plan(drawer,split='DEV')['status']=='BLOCKED'


def test_drawer_catalog_requires_ten_matching_successes_independently(monkeypatch):
    keys={f'robocasa.{task}.mimicgen.v1' for task in ('OpenDrawer','CloseDrawer')}
    monkeypatch.setattr(catalog,'_runtime',lambda *a:{'available':True,'reason':'','versions':{'mimicgen':'fixed','robomimic':'fixed'},'python':'/test/python'})
    monkeypatch.setattr(runtime,'execution_binding',lambda root,task:{'task_id':task,'mimicgen_input':{'selected_episodes':[{}]*10}})
    evidence={}
    monkeypatch.setattr(catalog,'_evidence',lambda:evidence)
    def items():return {v['task_id']:v for v in catalog.get_catalog(recipe_ids=keys)['items']}
    initial=items()
    assert not any(v['available'] for v in initial.values())
    for task,item in initial.items():
        evidence[item['id']]={'status':'passed','identity_sha256':item['identity_sha256'],'accepted_episodes':10 if task=='OpenDrawer' else 9}
    current=items()
    assert current['OpenDrawer']['available'] and not current['CloseDrawer']['available']
    assert all(v['source_episode_count']==10 for v in current.values())
    evidence[current['CloseDrawer']['id']]['accepted_episodes']=10
    assert all(v['available'] for v in items().values())
    evidence[current['CloseDrawer']['id']]['identity_sha256']=current['OpenDrawer']['identity_sha256']
    assert not items()['CloseDrawer']['available']


def test_g1_frozen_provider_identity_is_retired_after_layout_migration():
    # G1's historical gate used this closure before the declared asset binding migration.
    assert retired_provider_identity('robocasa_mimicgen')=='4d252267e911ee91bf913b1cc19f013591fa1e737cfd928e8d38778c33904554'
