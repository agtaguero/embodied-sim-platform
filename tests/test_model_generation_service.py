"""Collection lifecycle doubles are not evidence of a real model or native run."""
from copy import deepcopy
import json
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from local_platform.data_assets.service import DataAssetService
from local_platform.dataset_assets import PublishedDatasetAssets
from local_platform.generation.service import GenerationService
from local_platform.model_generation.service import ModelGenerationService
from local_platform.model_generation.api import mount_model_generation_api
from local_platform.model_generation.models import ModelGenerationRequest
from test_resource_evaluation_service import setup


@pytest.fixture
def collection(setup, monkeypatch):
    evaluation,manager,client,resources,request,execution,fixed=setup
    assets=DataAssetService(manager.directory)
    generation=GenerationService(manager,lambda:[])
    published=PublishedDatasetAssets(assets,generation,resources)
    published.start()
    service=ModelGenerationService(manager,evaluation,assets,published)
    monkeypatch.setattr(service.bindings,'runtime',evaluation.bindings.runtime)
    manager.model_generation=service
    mount_model_generation_api(client.app,service)
    request=dict(request,max_candidates=3,target_episodes=1,max_attempt_bytes=1024**2,max_storage_bytes=6*1024**2,minimum_free_bytes=0)
    yield service,manager,client,assets,generation,request
    service.close(); assets.close()


def test_frozen_seeds_shared_split_and_idempotent_plan(collection):
    service,manager,client,assets,generation,request=collection
    plan=service.create_plan(request,'frozen')
    assert service.create_plan(request,'frozen')['id']==plan['id']
    assert plan['candidate_policy_seeds']==[42,43,44]
    assert plan['local_concurrency']==1 and 'resource_binding' not in plan
    with pytest.raises(HTTPException): service.create_plan(dict(request,policy_seed=9),'frozen')
    with pytest.raises(HTTPException): service.create_plan(dict(request,split='TEST'))
    private,_=service._load(plan['id'])
    family=private['resource_binding']['instances'][0]['source_family_id']
    assert generation._families()[family]=='TRAIN'
    for i,member in enumerate(private['_members']):
        assert member['execution_binding']['frozen_contract']['policy_seed']==42+i
        assert member['execution_binding']['policy']['protocol']['seed']==42+i
    assert client.post('/api/model-generation/plans',json={**request,'url':'file:///tmp/x'}).status_code==422


def test_cancel_resume_retains_attempt_and_budget_then_exhausts(collection):
    service,manager,_,_,_,request=collection
    plan=service.create_plan(request)
    service.execute_plan(plan['id']); service._tick(plan['id'])
    first=service.get_plan(plan['id']); run=first['attempts'][0]['run_id']
    assert first['reserved_storage_bytes']==2*1024**2
    assert service.execute_plan(plan['id'])['attempts']==first['attempts']
    service.cancel(plan['id']); service._tick(plan['id']); service._tick(plan['id'])
    cancelled=service.get_plan(plan['id'])
    assert cancelled['status']=='CANCELLED' and cancelled['attempts'][0]['status']=='DIAGNOSTIC'
    assert manager.store.get(run)['status']=='cancelled'
    with pytest.raises(HTTPException): manager.delete(run)
    service.resume(plan['id']); service._tick(plan['id'])
    second=service.get_plan(plan['id'])
    assert len(second['attempts'])==2 and second['reserved_storage_bytes']==4*1024**2
    assert second['attempts'][1]['policy_seed']==43
    manager.store.update(second['attempts'][1]['run_id'],status='failed',error='controlled')
    service._tick(plan['id']); service._tick(plan['id'])
    third=service.get_plan(plan['id'])
    manager.store.update(third['attempts'][2]['run_id'],status='failed',error='controlled')
    service._tick(plan['id']); service._tick(plan['id'])
    final=service.get_plan(plan['id'])
    assert final['status']=='BUDGET_EXHAUSTED' and final['published_episodes']==0
    assert final['outcomes']['EXECUTION_ERROR']==3 and final['reserved_storage_bytes']==6*1024**2


def test_restart_marks_old_run_diagnostic_without_reusing_ordinal(collection):
    service,manager,_,assets,_,request=collection
    plan=service.create_plan(request);service.execute_plan(plan['id']);service._tick(plan['id'])
    original=service.get_plan(plan['id'])['attempts'][0]
    manager.store.recover()
    reopened=ModelGenerationService(manager,service.evaluation,assets,service.published)
    reopened._tick(plan['id']);reopened._tick(plan['id'])
    current=reopened.get_plan(plan['id'])
    assert current['attempts'][0]['id']==original['id'] and current['attempts'][0]['status']=='DIAGNOSTIC'
    assert current['attempts'][1]['ordinal']==1 and current['reserved_storage_bytes']==4*1024**2


def test_time_budget_includes_queue_and_archived_plan_never_resumes(collection):
    service,manager,_,_,_,request=collection
    plan=service.create_plan(dict(request,max_total_seconds=10))
    service.execute_plan(plan['id']);service._tick(plan['id'])
    _,state=service._load(plan['id']);state['active_since']=time.time()-11;service._state(plan['id'],state)
    service._tick(plan['id']);service._tick(plan['id']);service._tick(plan['id'])
    final=service.get_plan(plan['id'])
    assert final['status']=='BUDGET_EXHAUSTED' and final['elapsed_seconds']>=11
    assert len(final['attempts'])==1
    service.archive(plan['id'])
    with pytest.raises(HTTPException): service.resume(plan['id'])


def test_identity_drift_blocks_queue_and_public_checks_do_not_import_arrays(collection,monkeypatch):
    service,_,client,_,_,request=collection
    plan=service.create_plan(request)
    monkeypatch.setattr('local_platform.model_generation.service.implementation_identity',lambda:'f'*64)
    with pytest.raises(HTTPException): service.execute_plan(plan['id'])
    assert client.get('/api/model-generation/plans/'+plan['id']).status_code==200
    assert service.get_plan(plan['id'])['attempts']==[]


def test_storage_budget_validation():
    with pytest.raises(ValueError):
        ModelGenerationRequest.model_validate({'model_id':'x','instances':[],'max_attempt_bytes':10,'max_storage_bytes':1})


def test_cancel_during_result_check_cannot_override_terminal_state(collection):
    service,manager,_,_,_,request=collection
    plan=service.create_plan(request);service.execute_plan(plan['id']);service._tick(plan['id'])
    run=service.get_plan(plan['id'])['attempts'][0]['run_id']
    manager.store.update(run,status='running')
    # The native and independent checker can complete after this barrier.
    service.cancel(plan['id'])
    assert service._commit_result(run,{'execution_status':'completed'},False) is False
    assert manager.store.get(run)['status']=='cancelled' and manager.store.get(run)['result'] is None


def test_cancel_before_publication_commit_prevents_new_asset(collection):
    from local_platform.data_assets.rollouts import PublicationCancelled
    service,manager,_,_,_,request=collection
    plan=service.create_plan(request);service.execute_plan(plan['id']);service._tick(plan['id'])
    attempt=service.get_plan(plan['id'])['attempts'][0]
    manager.store.update(attempt['run_id'],status='succeeded')
    frozen,_=service._load(plan['id']);run=manager.store.get(attempt['run_id'],private=True)
    service.cancel(plan['id'])
    with pytest.raises(PublicationCancelled):
        with service.publication_guard(frozen,run):
            pytest.fail('publication must not reach commit')


def test_archive_releases_pin_with_committed_transaction(collection):
    service,_,_,_,_,request=collection
    plan=service.create_plan(request)
    service.archive(plan['id'])
    assert not service.bindings.repo.db.in_transaction
    with service.bindings.repo.transaction():
        assert not service.bindings.repo.db.execute("SELECT 1 FROM resource_external_references WHERE owner_kind='model_generation_plan' AND owner_id=?",(plan['id'],)).fetchone()
    # A new plan uses a fresh transaction after archive, without implicit BEGIN.
    assert service.create_plan(request)['status']=='READY'


def test_exclusive_restart_recovers_only_orphan_and_archived_plan_pins(collection):
    service,manager,_,assets,_,request=collection
    plan=service.create_plan(request)
    frozen,state=service._load(plan['id'])
    service._schedule(frozen,state,0)
    run=service.get_plan(plan['id'])['attempts'][0]['run_id']
    binding=frozen['resource_binding']
    service.bindings._pin('model_generation_plan','missing-plan',binding)
    service.bindings._pin('model_generation_run','missing-run',binding)
    service.bindings._pin('model_rollout_dataset','published-owner',binding)
    archived=service.create_plan(request)
    _,archived_state=service._load(archived['id'])
    archived_state['archived']=True
    service._state(archived['id'],archived_state)  # Crash before releasing this pin.
    reopened=ModelGenerationService(manager,service.evaluation,assets,service.published)
    with pytest.raises(RuntimeError):reopened._recover_pins()
    reopened.start();reopened.close()
    with service.bindings.repo.lock:
        owners={(r[0],r[1]) for r in service.bindings.repo.db.execute('SELECT DISTINCT owner_kind,owner_id FROM resource_external_references')}
    assert ('model_generation_plan','missing-plan') not in owners
    assert ('model_generation_run','missing-run') not in owners
    assert ('model_generation_plan',archived['id']) not in owners
    assert ('model_generation_plan',plan['id']) in owners
    assert ('model_generation_run',run) in owners
    assert ('model_rollout_dataset','published-owner') in owners


def test_second_controller_cannot_recover_first_owners(collection):
    service,manager,_,assets,_,_=collection
    service.start()
    second=ModelGenerationService(manager,service.evaluation,assets,service.published)
    with pytest.raises(RuntimeError,match='Another'):second.start()
    assert service.ownership is not None
