"""CPU observations of the official call protocol, not native acceptance."""
import copy
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_multi_door as provider
from local_platform.generation.robocasa_shared import mimicgen_dynamic as dynamic
from local_platform.data_assets.dataset import read_episode
from local_platform.generation.provider_registry import registration, load_provider
from tests.generation.test_robocasa_mimicgen_tasks_provider import FakeEnv, config, plan
from tests.generation.test_robocasa_mimicgen_multi_door_lineage import source_ranges


def test_original_randomization_called_once_and_returns_identical_object():
    returned = np.asarray(source_ranges()[1], dtype=np.int64)
    calls, observed = [], {}

    class Generator:
        def randomize_subtask_boundaries(self):
            calls.append(True)
            return returned

    generator = dynamic.observing_generator(Generator, observed)()
    assert generator.randomize_subtask_boundaries() is returned
    assert calls == [True]
    snapshot = copy.deepcopy(observed)
    returned[0, 0, 0] = 99
    assert observed == snapshot
    with pytest.raises(ValueError, match='more than once'):
        generator.randomize_subtask_boundaries()
    assert calls == [True]


@pytest.mark.parametrize('skips,lengths', [
    ([False, False, True, True], [2, 3, 0, 0]),
    ([False] * 4, [2, 3, 4, 5]),
    ([False] * 4, [2, 0, 4, 5]),
])
def test_skip_observes_each_original_call_once_and_empty_segments(skips, lengths):
    calls, extraction = [], []
    recorder = NS(actions=[], check=lambda: None, account=lambda value: None)

    class Interface:
        def skip_stage(self, stage):
            calls.append(stage)
            return skips[stage]

        def get_datagen_info(self):
            extraction.append(len(extraction))
            return NS(sample=len(extraction))

    wrapper = dynamic.DynamicStageInterface(Interface(), recorder)
    for stage in range(4):
        wrapper.get_datagen_info()  # Official generator does this even before skipped stages.
        assert wrapper.skip_stage(stage) is skips[stage]
        recorder.actions.extend([None] * lengths[stage])
    trace = wrapper.finish()
    assert calls == extraction == [0, 1, 2, 3]
    assert [row['action_end'] - row['action_start'] for row in trace] == lengths
    assert [row['skipped'] for row in trace] == skips


def install(monkeypatch, one_door, empty_stage):
    created, skips, extracts, randomizations = [], [], [], []

    def create_env(**kwargs):
        env = FakeEnv(kwargs['seed'])
        created.append(env)
        return env

    class Interface:
        DYNAMIC_STAGE_INDS = {0, 1, 2, 3}

        def get_datagen_info(self, **kwargs):
            extracts.append(kwargs)
            return NS(eef_pose=np.eye(4), target_pose=np.eye(4))

        def skip_stage(self, stage):
            skips.append(stage)
            return one_door and stage >= 2

    class Generator:
        def __init__(self, **kwargs):
            self.demo_keys = [f'demo_{i}' for i in range(1, 10)]
            self.src_subtask_indices = np.asarray(source_ranges()[0], dtype=np.int64)

        def randomize_subtask_boundaries(self):
            randomizations.append(True)
            return np.asarray(source_ranges()[1], dtype=np.int64)

        def generate(self, *, env, env_interface, **kwargs):
            assert kwargs['select_src_per_subtask'] is True
            env.reset()
            initial = env.get_state()
            self.randomize_subtask_boundaries()
            states, observations, actions, successes, indices = [], [], [], [], []
            for stage in range(4):
                env_interface.get_datagen_info()
                if env_interface.skip_stage(stage):
                    continue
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
    monkeypatch.setattr(dynamic, '_official_api', lambda: api)
    monkeypatch.setattr(dynamic, '_config', lambda *a: config())
    return created, skips, extracts, randomizations


@pytest.mark.parametrize('task_id', ['CloseCabinet', 'CloseFridge'])
@pytest.mark.parametrize('one_door,empty_stage', [(True, None), (False, None), (False, 2)])
def test_generator_records_only_actual_nonempty_stages_and_any_step_success(tmp_path, monkeypatch, task_id, one_door, empty_stage):
    created, skips, extracts, randomized = install(monkeypatch, one_door, empty_stage)
    spec = plan()
    identifier = 'robocasa_mimicgen_close_' + ('cabinet' if task_id == 'CloseCabinet' else 'fridge')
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
    expected = [0, 1] if one_door else [0, 1, 3] if empty_stage == 2 else [0, 1, 2, 3]
    assert p['executed_stage_indices'] == expected
    assert len(p['source_demo_inds']) == len(expected)
    assert p['source_demo_keys'] == [p['valid_source_demo_keys'][i] for i in p['source_demo_inds']]
    assert p['source_subtask_indices'][0][3] == [60, 100]
    assert p['randomized_source_subtask_indices'][0][3][0] < 0


@pytest.mark.parametrize('identifier', ['robocasa_mimicgen_close_cabinet', 'robocasa_mimicgen_close_fridge'])
def test_only_exact_registered_dynamic_provider_is_loaded(identifier):
    entry = registration(identifier)
    assert entry['module'] == 'robocasa_mimicgen_multi_door'
    task = 'CloseCabinet' if identifier.endswith('cabinet') else 'CloseFridge'
    assert [p for p in entry['sources'] if '/robocasa-mimicgen-tasks/' in p] == [
        f'config/generation/robocasa-mimicgen-tasks/{task}.json',
        f'config/generation/robocasa-mimicgen-tasks/assets/{task}.json']
    assert all(f'local_platform/generation/robocasa_mimicgen_multi_door_{suffix}.py' in entry['sources']
               for suffix in ('runtime', 'lineage'))
    assert load_provider(identifier) is provider
