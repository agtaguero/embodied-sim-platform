"""Official-pool plan admission and cross-method source split protection."""
import copy
import sys
from types import SimpleNamespace

from fastapi import HTTPException
import numpy as np
import pytest

from local_platform.generation_control import service as service_module
from local_platform.data_assets.dataset import atomic_json, read_episode, source_fingerprint, write_episode
from local_platform.generation.robocasa_mimicgen_lineage import families, validate_episode
from local_platform.generation_control.service import GenerationService
from local_platform.generation.source_replay import source_family


@pytest.fixture
def setup(tmp_path, monkeypatch, execution_capacity):
    original = dict(id='official-source', sha256='a'*64, task_id='PickPlaceCounterToSink',
                    robot_id='PandaOmron', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')
    fixed = dict(source=original, episodes=[{'key': f'episode_{i:06d}'} for i in range(3)])
    prepared = dict(sha256='b'*64, source_identity=copy.deepcopy(fixed), selected_episodes=[
        dict(hdf5_demo=f'demo_{i}', source_episode=f'episode_{i:06d}') for i in range(2)])
    recipe = dict(id='robocasa.PickPlaceCounterToSink.mimicgen.v1', task_id=original['task_id'],
        benchmark_id='robocasa', backend_id='mujoco', robot_id=original['robot_id'],
        control_mode=original['control_mode'], provider='robocasa_mimicgen', method='DEMO_AUGMENT',
        source_kind='official', available=True, release='one', identity_sha256='identity',
        execution=dict(python=sys.executable, official_source=fixed, mimicgen_input=prepared))
    monkeypatch.setattr(service_module, 'code_identity', lambda: 'unit-code')
    recipes = [recipe]
    manager = SimpleNamespace(directory=tmp_path/'data', compute_lock=execution_capacity)
    service = GenerationService(manager, lambda: copy.deepcopy(recipes))
    return service, recipes


def create(setup, **request):
    service, recipes = setup
    return service.create_plan(dict(recipe_id=recipes[0]['id'], target_episodes=1,
                                    max_candidates=50, seed=0, **request))


def candidate(service, plan, *, provenance=None):
    job = service.submit(plan['id'])
    directory = service._job_dir(job['id'])
    arrays = dict(obs__qpos=np.zeros((3,2)), command__environment_action=np.ones((2,2)),
                  rewards=np.ones(2), terminated=np.array([False,True]),
                  truncated=np.zeros(2,bool), sim_time_ns=np.array([0,10,20],np.int64))
    meta = dict(task_id=plan['recipe']['task_id'], source_family_id='temporary-worker-family',
                profile={'command_fields': {'environment_action': {'units':'normalized'}}},
                quality={'accepted':True, 'native_success':True}, provenance=provenance or dict(
                    input_sha256='b'*64, source_sha256='a'*64, source_demo_keys=['demo_0','demo_0']))
    path = write_episode(directory, 'candidate-000000', arrays, meta)
    atomic_json(directory/'candidates.json', [dict(candidate_id='candidate-000000', index=0,
        seed=0, status='accepted', episode_path=path)])
    return job, meta, arrays


def test_only_exact_official_mimicgen_binding_can_omit_published_source(setup):
    plan = create(setup)
    assert plan['status'] == 'READY' and 'source' not in plan
    # Augmentation is not bound by the finite SOURCE_REPLAY candidate limit.
    assert plan['request']['max_candidates'] == 50
    for field, changed in [('provider','another_augmentation'), ('source_kind','dataset'),
                           ('method','SOURCE_AUGMENTATION')]:
        recipe = setup[1][0]
        previous = recipe[field]; recipe[field] = changed
        blocked = create(setup)
        assert blocked['status'] == 'BLOCKED'
        assert any('选择已发布源数据集' in value for value in blocked['reasons'])
        recipe[field] = previous
    with pytest.raises(HTTPException) as error:
        create(setup, source_dataset_id='arbitrary-published-dataset')
    assert error.value.status_code == 422


def test_pool_and_individual_families_are_stable_across_transcription_seed_release_and_labels(setup):
    plan = create(setup)
    expected = families(plan)
    for i in range(2):
        assert expected['source_families'][f'episode_{i:06d}'] == source_family(plan, i)
    other = copy.deepcopy(plan)
    other['request']['seed'] = 17
    other['recipe']['release'] = 'next'
    other['execution']['mimicgen_input']['sha256'] = 'c'*64
    selected = other['execution']['mimicgen_input']['selected_episodes']
    selected.reverse()
    selected[0]['hdf5_demo'],selected[1]['hdf5_demo'] = 'demo_7','demo_5'
    assert families(other) == expected
    selected.pop()
    assert families(other)['pool_family'] != expected['pool_family']


@pytest.mark.parametrize('owner', ['pool', 'first', 'second'])
def test_create_and_submit_check_every_member_even_if_unused_by_generated_episode(setup, owner):
    service, _ = setup
    ready = create(setup)
    line = families(ready)
    family = line['pool_family'] if owner == 'pool' else list(line['source_families'].values())[0 if owner == 'first' else 1]
    atomic_json(service.root/'source-families.json', {family: 'DEV'})
    blocked = create(setup)
    assert blocked['status'] == 'BLOCKED'
    with pytest.raises(HTTPException) as error:
        service.submit(ready['id'])
    assert error.value.status_code == 409
    assert service.list_jobs()['items'] == []


@pytest.mark.parametrize('bad', ['empty', 'duplicate_label', 'duplicate_source', 'unknown_source', 'archive_changed', 'missing_input'])
def test_bad_pool_bindings_block_plan_creation(setup, bad):
    prepared = setup[1][0]['execution']['mimicgen_input']
    if bad == 'empty': prepared['selected_episodes'] = []
    elif bad == 'duplicate_label': prepared['selected_episodes'][1]['hdf5_demo'] = 'demo_0'
    elif bad == 'duplicate_source': prepared['selected_episodes'][1]['source_episode'] = 'episode_000000'
    elif bad == 'unknown_source': prepared['selected_episodes'][1]['source_episode'] = 'episode_999999'
    elif bad == 'archive_changed': prepared['source_identity']['source']['sha256'] = 'd'*64
    else: setup[1][0]['execution']['mimicgen_input'] = None
    assert create(setup)['status'] == 'BLOCKED'


@pytest.mark.parametrize('field,value', [('input_sha256','c'*64), ('source_sha256','c'*64),
    ('source_demo_keys',[]), ('source_demo_keys',['demo_99']), ('source_demo_keys','demo_0'),
    ('source_demo_keys',[0])])
def test_publication_rejects_forged_or_missing_actual_source_lineage(setup, field, value):
    service, _ = setup
    plan = create(setup)
    provenance = dict(input_sha256='b'*64, source_sha256='a'*64, source_demo_keys=['demo_0'])
    provenance[field] = value
    job, _, _ = candidate(service, plan, provenance=provenance)
    with pytest.raises(ValueError, match='source demo lineage'):
        service._publish_job(job['id'], plan)
    assert service.list_datasets()['items'] == []
    assert service._families() == {}


def test_publication_overwrites_temporary_worker_family_and_reserves_the_whole_pool(setup):
    service, recipes = setup
    plan = create(setup)
    line = families(plan)
    job, metadata, arrays = candidate(service, plan)
    assert validate_episode(plan, metadata) == line['pool_family']
    # Existing byte aliases must not replace the required canonical pool label.
    fingerprint = source_fingerprint(metadata, arrays)
    atomic_json(service.root/'source-family-aliases.json', {fingerprint:'existing-import-family'})
    atomic_json(service.root/'source-families.json', {'existing-import-family':'TRAIN'})
    result = service._publish_job(job['id'], plan)
    assert result['accepted_episodes'] == 1
    published, _ = read_episode(service.dataset_directory(result['id']), result['episodes'][0]['path'])
    assert published['source_family_id'] == line['pool_family']
    owners = service._families()
    assert all(owners[x] == 'TRAIN' for x in [line['pool_family'], *line['source_families'].values()])
    assert service._family_aliases()[fingerprint] == 'existing-import-family'
    # A future official replay of the second, unused source is still blocked in DEV.
    replay = copy.deepcopy(recipes[0])
    replay.update(id='replay', provider='source_replay_robocasa', method='SOURCE_REPLAY')
    recipes.append(replay)
    blocked = service.create_plan(dict(recipe_id='replay', target_episodes=1, max_candidates=1, seed=1, split='DEV'))
    assert blocked['status'] == 'BLOCKED'
    finite = service.create_plan(dict(recipe_id='replay', max_candidates=4))
    assert finite['status'] == 'BLOCKED' and any('源数量' in reason for reason in finite['reasons'])


def test_racing_split_claim_is_rejected_at_publication(setup):
    service, _ = setup
    plan = create(setup)
    job, _, _ = candidate(service, plan)
    selected = list(families(plan)['source_families'].values())[1]
    atomic_json(service.root/'source-families.json', {selected:'DEV'})
    with pytest.raises(HTTPException) as error:
        service._publish_job(job['id'], plan)
    assert error.value.status_code == 409
    assert service.list_datasets()['items'] == []
    assert service._families() == {selected:'DEV'}
