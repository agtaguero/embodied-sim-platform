"""Open-specific binding and passive stage observations; no native acceptance."""
import copy
import sys
import threading
from types import SimpleNamespace as NS

import numpy as np
import pytest
from fastapi import HTTPException

from local_platform.generation import catalog
from local_platform.generation_control import service as service_module
from local_platform.generation import robocasa_mimicgen_multi_door as close_provider
from local_platform.generation import robocasa_mimicgen_multi_door_lineage as close_lineage
from local_platform.generation import robocasa_mimicgen_multi_door_runtime as close_runtime
from local_platform.generation import robocasa_mimicgen_open_multi_door as provider
from local_platform.generation import robocasa_mimicgen_open_multi_door_lineage as lineage
from local_platform.generation import robocasa_mimicgen_open_multi_door_runtime as runtime
from local_platform.data_assets.dataset import atomic_json, read_episode, write_episode
from local_platform.generation.provider_registry import registration, load_provider
from local_platform.generation.robocasa_mimicgen_tasks_source import load_task_definition
from local_platform.generation_control.service import GenerationService
from tests.generation.test_robocasa_mimicgen_multi_door_lineage import source_ranges as close_source_ranges
from tests.generation.test_robocasa_mimicgen_tasks_lineage import bound_plan
from tests.generation.test_robocasa_mimicgen_tasks_provider import FakeEnv, config, plan
from tests.generation.test_robocasa_mimicgen_tasks_runtime import make_bound_input
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity

TASKS = ['OpenCabinet', 'OpenFridge']


def source_ranges():
    raw, _ = close_source_ranges()
    randomized = copy.deepcopy(raw)
    for row in randomized:
        for stage in range(3):
            row[stage + 1][0] = row[stage][1]
    return raw, randomized


def stage_record(empty_stage=None):
    raw, randomized = source_ranges()
    trace, indices, executed = [], [], []
    for stage in range(4):
        start = len(indices)
        if stage != empty_stage:
            indices.append([0, 1, 4, 5][stage])
            executed.append(stage)
        trace.append(dict(stage_index=stage, skipped=False,
                          action_start=start, action_end=len(indices)))
    return dict(dynamic_stage_trace=trace, executed_stage_indices=executed,
        source_subtask_indices=raw, randomized_source_subtask_indices=randomized,
        source_demo_inds=indices, source_demo_labels=list(indices))


def test_open_reuses_only_unchanged_passive_observers():
    assert provider.DynamicStageInterface is close_provider.DynamicStageInterface
    assert provider.observing_generator is close_provider.observing_generator
    assert provider.verify_execution is runtime.verify_execution
    assert provider.validate_dynamic_stages is lineage.validate_dynamic_stages


@pytest.mark.parametrize('identifier,expected', [
    ('robocasa_mimicgen_close_cabinet', '2489f130568f7ab3133d7b05e7920ff52e2fbe8a6f37e649860b9d6b37b0a4de'),
    ('robocasa_mimicgen_close_fridge', '97f328c0af17bf21873efdf7ea779be1c03f2961974d34a878a65e22069f0fcc'),
])
def test_prior_close_provider_identity_is_retired_after_layout_migration(identifier, expected):
    assert retired_provider_identity(identifier) == expected


@pytest.mark.parametrize('empty_stage', [None, 2])
def test_zero_offsets_keep_raw_terminal_separate_from_actual_eligibility(empty_stage):
    p = stage_record(empty_stage)
    valid = [f'demo_{i}' for i in range(1, 10)]
    eligible = lineage.validate_dynamic_stages(p, len(p['source_demo_labels']), valid)
    assert p['source_subtask_indices'][0][2] == [-(2**31), -(2**31)]
    assert p['source_subtask_indices'][0][3] == [60, 100]
    assert p['randomized_source_subtask_indices'][0][3] == [-(2**31), 100]
    assert eligible == [valid, valid, valid[4:], valid[4:]]
    with pytest.raises(ValueError, match='offsets'):
        close_lineage.validate_dynamic_stages(p, len(p['source_demo_labels']), valid)


@pytest.mark.parametrize('change', ['close_skips', 'offset', 'repaired_sentinel',
    'stage_order', 'labels', 'padded_indices', 'unavailable_terminal', 'no_eligible_empty'])
def test_open_rejects_close_policy_or_fabricated_stage_lineage(change):
    p = stage_record(2 if change == 'no_eligible_empty' else None)
    valid = [f'demo_{i}' for i in range(1, 10)]
    if change == 'close_skips':
        for row in p['dynamic_stage_trace'][2:]:
            row.update(skipped=True, action_start=2, action_end=2)
        p.update(source_demo_inds=[0, 1], source_demo_labels=[0, 1], executed_stage_indices=[0, 1])
    elif change == 'offset':
        p['randomized_source_subtask_indices'] = close_source_ranges()[1]
    elif change == 'repaired_sentinel':
        p['randomized_source_subtask_indices'][0][3][0] = 60
    elif change == 'stage_order': p['dynamic_stage_trace'][2]['stage_index'] = 1
    elif change == 'labels': p['source_demo_labels'][2] = 0
    elif change == 'padded_indices': p['source_demo_inds'].append(0)
    elif change == 'unavailable_terminal':
        p['source_demo_inds'][-1] = p['source_demo_labels'][-1] = 0
    else:
        for key in ('source_subtask_indices', 'randomized_source_subtask_indices'):
            p[key] = [copy.deepcopy(p[key][0]) for _ in valid]
    with pytest.raises(ValueError):
        lineage.validate_dynamic_stages(p, len(p['source_demo_labels']), valid)


@pytest.mark.parametrize('task_id', TASKS)
def test_exact_open_runtime_preserves_official_stage_spec(tmp_path, monkeypatch, task_id):
    f = make_bound_input(tmp_path, monkeypatch, task_id, runtime=runtime)
    result = runtime.verify_execution(f.spec)
    assert f.fresh_calls == [False, True]
    stages = result['mimicgen_runtime']['official_subtasks']
    assert [v['effective']['object_ref'] for v in stages] == ['handle_1', 'handle_1', 'handle_2', 'handle_2']
    assert [v['effective']['subtask_term_signal'] for v in stages] == [
        'stage_contact_handle_1', 'stage_open_door_1', 'stage_contact_handle_2', None]
    assert [v['effective']['subtask_term_offset_range'] for v in stages] == [[0, 0]] * 4
    assert [v['effective']['pad_zero'] for v in stages] == [None, None, [0, 150], None]
    assert all(v['effective']['action_noise'] == .05 and
        v['effective']['num_interpolation_steps'] == 5 and
        v['effective']['selection_strategy_kwargs'] == {'nn_k': 5} for v in stages)
    with pytest.raises(ValueError, match='exact CloseCabinet'):
        close_runtime.task_binding(task_id)
    with pytest.raises(ValueError, match='exact OpenCabinet'):
        runtime.task_binding('CloseCabinet')
    f.prepared.write_bytes(b'changed')
    with pytest.raises(ValueError):
        runtime.verify_execution(f.spec)


def install(monkeypatch, handle_count, empty_stage):
    created, skips, extracts, randomizations = [], [], [], []

    def create_env(**kwargs):
        env = FakeEnv(kwargs['seed'])
        created.append(env)
        return env

    class Interface:
        def get_datagen_info(self, **kwargs):
            extracts.append(kwargs)
            return NS(eef_pose=np.eye(4), target_pose=np.eye(4))

        def _get_handles(self):
            return [object()] * handle_count, 'body'

        def skip_stage(self, stage):
            skips.append(stage)
            # Preserve the frozen Open tuple-length decision, including one handle.
            return stage >= 2 and len(self._get_handles()) < 2

    class Generator:
        def __init__(self, **kwargs):
            self.demo_keys = [f'demo_{i}' for i in range(1, 10)]
            self.src_subtask_indices = np.asarray(source_ranges()[0], dtype=np.int64)
            self.returned_ranges = np.asarray(source_ranges()[1], dtype=np.int64)

        def randomize_subtask_boundaries(self):
            randomizations.append(True)
            return self.returned_ranges

        def generate(self, *, env, env_interface, **kwargs):
            assert kwargs['select_src_per_subtask'] is True
            env.reset()
            initial = env.get_state()
            assert self.randomize_subtask_boundaries() is self.returned_ranges
            states, observations, actions, successes, indices = [], [], [], [], []
            for stage in range(4):
                env_interface.get_datagen_info()
                assert env_interface.skip_stage(stage) is False
                if stage == empty_stage:
                    continue
                states.append(env.get_state()['states'])
                observations.append(env.get_observation())
                action = np.arange(12, dtype=np.float64) / 16 + stage / 100
                env_interface.get_datagen_info(action=action)
                env.step(action)
                actions.append(action)
                successes.append(env.is_success()['task'])
                indices.append([0, 1, 4, 5][stage])
            return dict(initial_state=initial, states=states, observations=observations,
                actions=np.asarray(actions), success=any(successes), src_demo_inds=indices,
                src_demo_labels=np.asarray(indices, dtype=np.int64)[:, None])

    api = NS(create_env=create_env, generator=Generator, make_interface=lambda *a, **kw: Interface(),
        task_spec=NS(from_json=lambda value: value),
        demo_keys=lambda *a, **kw: [f'demo_{i}' for i in range(10)],
        env_metadata=lambda **kw: dict(env_kwargs=dict(controller_configs=dict(type='HYBRID_MOBILE_BASE'))))
    monkeypatch.setattr(provider, 'verify_execution', lambda spec: None)
    monkeypatch.setattr(provider, '_official_api', lambda: api)
    monkeypatch.setattr(provider, '_config', lambda *a: config())
    return created, skips, extracts, randomizations


@pytest.mark.parametrize('task_id,handle_count,empty_stage', [
    ('OpenCabinet', 1, None), ('OpenFridge', 2, None), ('OpenCabinet', 1, 2)])
def test_original_four_calls_and_actual_segments_preserve_any_step_success(
        tmp_path, monkeypatch, task_id, handle_count, empty_stage):
    created, skips, extracts, randomized = install(monkeypatch, handle_count, empty_stage)
    spec = plan()
    identifier = runtime.TASK_PROVIDERS[task_id]
    spec['recipe'].update(id=f'robocasa.{task_id}.mimicgen.v1', task_id=task_id, provider=identifier)
    spec['execution']['mimicgen_prepared']['interface_name'] = 'MG_' + task_id
    spec['execution']['mimicgen_runtime']['official_subtasks'] = [{}] * 4
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert result['accepted_episodes'] == 1
    env = created[0]
    assert env.closed and env.resets == env.forwards == 1
    assert randomized == [True] and skips == [0, 1, 2, 3]
    assert len(extracts) == 4 + len(env.actions)
    metadata, arrays = read_episode(tmp_path, result['candidates'][0]['episode_path'])
    assert arrays['command__environment_action'].tobytes() == np.asarray(env.actions).tobytes()
    p, quality = metadata['provenance'], metadata['quality']
    assert quality['native_success'] is quality['official_any_step_success'] is True
    assert quality['final_native_success'] is False
    assert p['executed_stage_indices'] == ([0, 1, 3] if empty_stage == 2 else [0, 1, 2, 3])
    assert [row['skipped'] for row in p['dynamic_stage_trace']] == [False] * 4
    assert p['source_demo_keys'] == [p['valid_source_demo_keys'][i] for i in p['source_demo_inds']]


@pytest.fixture(params=TASKS)
def open_service(request, tmp_path, monkeypatch):
    def binding(task_id):
        value = copy.deepcopy(load_task_definition(task_id))
        value['runtime'].update(input_sha256='b' * 64, prepared=dict(sha256='c' * 64))
        return value, value['runtime']
    monkeypatch.setattr(lineage, 'task_binding', binding)
    monkeypatch.setattr(runtime, 'task_binding', binding)
    spec = bound_plan(request.param)
    recipe = spec['recipe']
    recipe.update(available=True, release='1.0.0', identity_sha256='unit-identity',
                  execution=dict(python=sys.executable, **spec['execution']))
    monkeypatch.setattr(service_module, 'code_identity', lambda: 'unit-worker')
    manager = NS(directory=tmp_path/'data', compute_lock=threading.Lock())
    return GenerationService(manager, lambda: [copy.deepcopy(recipe)]), spec


@pytest.mark.parametrize('forged', [False, True])
def test_open_publication_dispatch_rechecks_trace_and_reserves_whole_pool(open_service, forged):
    service, spec = open_service
    assert service_module._official_mimicgen_lineage(spec['recipe']) is lineage
    ready = service.create_plan(dict(recipe_id=spec['recipe']['id'], target_episodes=1, max_candidates=20, seed=42))
    assert ready['status'] == 'READY'
    job = service.submit(ready['id'])
    directory = service._job_dir(job['id'])
    source = spec['execution']['official_source']['source']
    observed = stage_record(empty_stage=2)
    valid = [f'demo_{i}' for i in range(1, 10)]
    metadata = dict(task_id=source['task_id'], source_family_id='worker-family',
        profile={'command_fields': {'environment_action': {'units': 'normalized'}}},
        quality=dict(steps=3, accepted=True, native_success=True),
        provenance=dict(provider=spec['recipe']['provider'], generation_method='DEMO_AUGMENT',
            task_id=source['task_id'], source_id=source['id'], source_sha256=source['sha256'],
            input_sha256='b'*64, prepared_sha256='c'*64,
            source_demo_keys=[valid[i] for i in observed['source_demo_inds']],
            valid_source_demo_keys=valid, excluded_source_demo_keys=['demo_0'], **observed))
    if forged: metadata['provenance']['dynamic_stage_trace'][2]['skipped'] = True
    arrays = dict(obs__qpos=np.zeros((4, 2)), command__environment_action=np.ones((3, 2)),
        rewards=np.ones(3), terminated=np.asarray([False, False, True]),
        truncated=np.zeros(3, bool), sim_time_ns=np.arange(4, dtype=np.int64)*10)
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
    assert len(family['source_families']) == 10
    assert all(service._families()[owner] == 'TRAIN' for owner in family['source_families'].values())
    reserved = service.create_plan(dict(recipe_id=spec['recipe']['id'], target_episodes=1,
                                        max_candidates=20, seed=43))
    assert reserved['status'] == 'READY'
    owner = next(iter(family['source_families']))
    atomic_json(service.root/'source-families.json', {family['source_families'][owner]: 'DEV'})
    blocked = service.create_plan(dict(recipe_id=spec['recipe']['id'], target_episodes=1, max_candidates=20))
    assert blocked['status'] == 'BLOCKED'
    with pytest.raises(HTTPException): service.submit(reserved['id'])


def test_catalog_open_route_uses_own_partial_admission_and_registration(monkeypatch):
    keys = {f'robocasa.{task}.mimicgen.v1' for task in TASKS}
    calls, evidence = [], {}
    monkeypatch.setattr(catalog, '_runtime', lambda *a: dict(available=True, reason='',
        versions={'mimicgen': 'fixed', 'robomimic': 'fixed'}, python='/test/python'))
    def binding(root, task):
        calls.append(task)
        return dict(task_id=task, mimicgen_input={'selected_episodes': [{}]*10})
    monkeypatch.setattr(runtime, 'execution_binding', binding)
    monkeypatch.setattr(close_runtime, 'execution_binding', lambda *a, **kw: pytest.fail('Close route used'))
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    def items(): return {v['task_id']: v for v in catalog.get_catalog(recipe_ids=keys)['items']}
    initial = items()
    assert set(calls) == set(TASKS)
    assert not any(v['available'] for v in initial.values())
    selected = initial['OpenCabinet']
    from local_platform.generation.acceptance import admission_evidence_fields
    evidence[selected['id']] = dict(identity_sha256=selected['identity_sha256'],
        accepted_episodes=1, **admission_evidence_fields(1, shortfall_reason='candidate_budget'))
    current = items()
    assert current['OpenCabinet']['available'] and not current['OpenFridge']['available']
    evidence[selected['id']]['identity_sha256'] = initial['OpenFridge']['identity_sha256']
    assert not any(v['available'] for v in items().values())
    for task, identifier in runtime.TASK_PROVIDERS.items():
        entry = registration(identifier)
        assert entry['module'] == 'robocasa_mimicgen_open_multi_door'
        assert [p for p in entry['sources'] if '/robocasa-mimicgen-tasks/' in p] == [
            f'config/generation/robocasa-mimicgen-tasks/{task}.json',
            f'config/generation/robocasa-mimicgen-tasks/assets/{task}.json']
        assert 'local_platform/generation/robocasa_mimicgen_multi_door.py' in entry['sources']
        assert all(f'local_platform/generation/robocasa_mimicgen_open_multi_door_{suffix}.py' in entry['sources']
                   for suffix in ('runtime', 'lineage'))
        assert load_provider(identifier) is provider
