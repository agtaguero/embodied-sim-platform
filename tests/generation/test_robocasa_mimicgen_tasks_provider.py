"""CPU contract tests; fake native calls are not simulator acceptance evidence."""
from contextlib import nullcontext
import copy
import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_tasks as entry_provider
from local_platform.generation.robocasa_shared import mimicgen_tasks as provider
from local_platform.generation.robocasa_shared.mimicgen import RecordingEnv
from local_platform.generation.robocasa_mimicgen_tasks_runtime import resolved_gripper_binding
from local_platform.data_assets.dataset import read_episode
from local_platform.generation.native import CandidateStop, candidate_seed
from local_platform.generation.provider_registry import registration, load_provider


def plan():
    return dict(sha256='a' * 64,
        recipe=dict(id='robocasa.CloseFridgeDrawer.mimicgen.v1', task_id='CloseFridgeDrawer', provider='robocasa_mimicgen_close_fridge_drawer',
                    control_mode='HYBRID_MOBILE_BASE_OSC_POSE', release='1'),
        request=dict(seed=17, max_candidates=2, target_episodes=1, max_steps=5,
                     max_wall_seconds=30, max_bytes=20 * 1024**2),
        execution=dict(mimicgen_prepared=dict(path='prepared.hdf5', sha256='p' * 64,
            demo_keys=[f'demo_{i}' for i in range(10)], interface_name='MG_CloseFridgeDrawer', interface_type='robosuite'),
            mimicgen_input=dict(sha256='i' * 64, source_identity=dict(source=dict(id='source', sha256='s' * 64))),
            mimicgen_runtime=dict(resolved_gripper_binding=reference_gripper_binding(),
                official_subtasks=[{}, {}], template=dict(path='template.json', sha256='t' * 64),
                pretrain_compat=dict(path='official.py', sha256='c' * 64,
                    kwargs=dict(layout_ids=-2, style_ids=-2, obj_instance_split='pretrain')),
                sources={name: dict(revision=name) for name in ('mimicgen', 'robomimic', 'robocasa', 'robosuite')})))


def config():
    result = NS(experiment=NS(task=NS(name=None, robot=None, gripper=None,
        kwargs=dict(layout_ids=-2, style_ids=-2, obj_instance_split='pretrain')),
        generation=NS(select_src_per_subtask=True, transform_first_robot_pose=True,
                      interpolate_from_last_target_pose=True)),
        task=NS(task_spec=NS(dump=lambda: '{}')))
    result.dump = lambda: json.dumps(dict(official_template=True))
    return result


class FakeEnv:
    def __init__(self, seed, *, succeeds=True, mutate_forward=False):
        self.seed, self.succeeds, self.mutate_forward = seed, succeeds, mutate_forward
        self.steps, self.resets, self.forwards, self.closed = 0, 0, 0, False
        self.actions = []
        self.base_env = self
        self.robots = [None]
        self.done = False
        self.control_freq = 20
        self.sim = NS(data=NS(time=0., ctrl=np.zeros(12)),
            model=NS(opt=NS(timestep=.002)),
            get_state=lambda: NS(flatten=self.state), forward=self.forward)

    def state(self):
        return np.asarray([self.sim.data.time, self.steps, self.seed], dtype=np.float64)

    def reset(self):
        self.robots = [NS(robot_model=NS(default_gripper={'right': 'PandaGripper'}),
            gripper_type={'right': 'default'}, gripper={'right': NS(dof=1)})]
        self.steps, self.sim.data.time = 0, 0.
        self.resets += 1
        return self.get_observation()

    def get_state(self):
        return dict(states=self.state(), model='<mujoco seed="%s"/>' % self.seed,
                    ep_meta=json.dumps(dict(scene_seed=self.seed)))

    def get_observation(self):
        result = {camera + '_image': np.full((128, 128, 3), self.steps, dtype=np.uint8)
                  for camera in provider.CAMERAS}
        result.update(robot0_joint_pos=np.asarray([self.steps], dtype=np.float64),
                      object=np.asarray([100 + self.steps], dtype=np.float64))
        return result

    def is_success(self):
        return dict(task=self.succeeds and self.steps == 1)

    def step(self, action):
        self.actions.append(action.copy())
        self.steps += 1
        self.sim.data.time += .05
        self.done = self.steps == 1  # Native flags do not truncate the official algorithm.
        return self.get_observation(), .125 * self.steps, False, {}

    def forward(self):
        self.forwards += 1
        if self.mutate_forward:
            self.sim.data.ctrl[0] += 1

    def close(self):
        self.closed = True



def reference_gripper_binding():
    env = FakeEnv(1)
    env.reset()
    return resolved_gripper_binding(env)


def test_uninitialized_gripper_is_not_inferred():
    env = FakeEnv(1)
    with pytest.raises(ValueError, match='not initialized'):
        resolved_gripper_binding(env)
    assert env.resets == 0 and not env.actions

def install(monkeypatch, *, succeeds=True, corruption=None, mutate_forward=False, valid_count=9, stage_count=2):
    created, calls, verify_calls = [], [], []
    def create_env(**kwargs):
        calls.append(('create', copy.deepcopy(kwargs)))
        env = FakeEnv(kwargs['seed'], succeeds=succeeds, mutate_forward=mutate_forward)
        created.append(env)
        return env

    class Generator:
        def __init__(self, **kwargs):
            calls.append(('generator', kwargs))
            # MimicGen can exclude source demonstrations during annotation parsing.
            self.demo_keys = kwargs['demo_keys'][1:1 + valid_count]

        def generate(self, *, env, env_interface, **kwargs):
            calls.append(('generate', kwargs))
            env.reset()
            initial = env.get_state()
            states, observations, actions, successes = [], [], [], []
            for step in range(2):
                states.append(env.get_state()['states'])
                observations.append(env.get_observation())
                action = np.arange(12, dtype=np.float64) / 16 + step / 100
                env_interface.get_datagen_info(action=action)
                env.step(action)
                actions.append(action.copy())
                successes.append(env.is_success()['task'])
            result = dict(initial_state=initial, states=states, observations=observations,
                actions=np.asarray(actions), success=any(successes),
                src_demo_inds=[0, 3], src_demo_labels=np.asarray([[0], [3]], dtype=np.int64))
            if stage_count == 1:
                result.update(src_demo_inds=[0], src_demo_labels=np.asarray([[0], [0]], dtype=np.int64))
            elif not kwargs['select_src_per_subtask']:
                result.update(src_demo_inds=[0, 0], src_demo_labels=np.asarray([[0], [0]], dtype=np.int64))
            if corruption == 'actions':
                result['actions'][0, 0] += .5
            elif corruption == 'states':
                result['states'][0][1] += .5
            elif corruption == 'indices':
                result['src_demo_inds'] = [99]
            elif corruption == 'success':
                result['success'] = not result['success']
            elif corruption == 'images':
                result['observations'][0][provider.CAMERAS[0] + '_image'] = np.zeros((1, 1, 3), np.uint8)
            return result

    api = NS(create_env=create_env, generator=Generator,
        make_interface=lambda *a, **kw: NS(get_datagen_info=lambda **kw: NS(eef_pose=np.eye(4), target_pose=np.eye(4))),
        task_spec=NS(from_json=lambda value: value),
        demo_keys=lambda *a, **kw: [f'demo_{i}' for i in range(10)],
        env_metadata=lambda **kw: dict(env_name='CloseFridgeDrawer',
            env_kwargs=dict(controller_configs=dict(type='HYBRID_MOBILE_BASE'))))
    monkeypatch.setattr(provider, 'verify_execution', lambda spec: verify_calls.append(spec))
    monkeypatch.setattr(provider, '_official_api', lambda: api)
    monkeypatch.setattr(provider, '_config', lambda *args: config())
    return created, calls, verify_calls


@pytest.mark.parametrize('provider_id', ['robocasa_mimicgen_close_fridge_drawer',
    'robocasa_mimicgen_open_dishwasher', 'robocasa_mimicgen_close_dishwasher',
    'robocasa_mimicgen_open_microwave', 'robocasa_mimicgen_close_microwave',
    'robocasa_mimicgen_open_stand_mixer_head', 'robocasa_mimicgen_close_stand_mixer_head',
    'robocasa_mimicgen_open_electric_kettle_lid', 'robocasa_mimicgen_close_electric_kettle_lid',
    'robocasa_mimicgen_turn_on_electric_kettle',
    'robocasa_mimicgen_turn_on_sink_faucet', 'robocasa_mimicgen_turn_off_sink_faucet',
    'robocasa_mimicgen_adjust_water_temperature', 'robocasa_mimicgen_turn_sink_spout',
    'robocasa_mimicgen_turn_on_microwave', 'robocasa_mimicgen_turn_off_microwave',
    'robocasa_mimicgen_turn_on_stove', 'robocasa_mimicgen_turn_off_stove',
    'robocasa_mimicgen_open_blender_lid', 'robocasa_mimicgen_close_blender_lid',
    'robocasa_mimicgen_turn_on_blender',
    'robocasa_mimicgen_coffee_serve_mug', 'robocasa_mimicgen_coffee_setup_mug',
    'robocasa_mimicgen_start_coffee_machine'])
def test_registered_lazy_provider(provider_id):
    assert registration(provider_id)['module'] == 'robocasa_mimicgen_tasks'
    assert load_provider(provider_id) is entry_provider
    assert entry_provider.generate is provider.generate


def test_recording_interface_preserves_each_official_pose_sample_once():
    from local_platform.generation.robocasa_shared.mimicgen import RecordingInterface

    # StartCoffeeMachine chooses its button on each official pose extraction.
    # The recorder must neither cache that result nor cause an extra extraction.
    calls, checks, accounted, returned = [], [], [], []

    class Interface:
        def get_datagen_info(self, *args, **kwargs):
            calls.append((args, kwargs))
            value = NS(object_poses={'button': f'official-sample-{len(calls)}'})
            returned.append(value)
            return value

    wrapper = RecordingInterface(Interface(), NS(
        check=lambda: checks.append(True), account=accounted.append))
    action = np.zeros(12, dtype=np.float64)
    first = wrapper.get_datagen_info('state', action=action)
    second = wrapper.get_datagen_info(action=action)
    assert calls == [(('state',), {'action': action}), ((), {'action': action})]
    assert first is returned[0] and second is returned[1]
    assert first.object_poses != second.object_poses
    assert len(checks) == len(accounted) == 2
    assert all(record is vars(value) for record, value in zip(accounted, returned))


@pytest.mark.parametrize('object_ref,contact', [
    ('handle', 'stage_contact_handle'),
    ('spout', 'stage_contact_spout'),
])
@pytest.mark.parametrize('contact_value,success', [(True, False), (False, True)])
def test_sink_interfaces_preserve_official_contact_and_success_signals(object_ref, contact, contact_value, success):
    from local_platform.generation.robocasa_shared.mimicgen import RecordingInterface

    # Geometry and sink predicates belong to the official interface. The adapter
    # must preserve independent native signals, rather than infer one from another.
    calls, accounted = [], []
    value = NS(object_poses={object_ref: np.eye(4)},
               subtask_term_signals={contact: contact_value, 'success': success})
    skip = lambda *args: False
    postprocess = lambda result: result
    interface = NS(get_datagen_info=lambda **kwargs: (calls.append(kwargs), value)[1],
                   skip_stage=skip, postprocess_datagen_info=postprocess)
    wrapper = RecordingInterface(interface, NS(check=lambda: None, account=accounted.append))
    action = np.arange(12, dtype=np.float64)
    actual = wrapper.get_datagen_info(action=action)
    assert actual is value and accounted == [vars(value)]
    assert calls == [{'action': action}]
    assert actual.subtask_term_signals == {contact: contact_value, 'success': success}
    assert wrapper.skip_stage is skip and wrapper.postprocess_datagen_info is postprocess


@pytest.mark.parametrize('task_id', ['CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnMicrowave', 'TurnOffMicrowave', 'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine'])
def test_exact_commands_real_terminal_transient_success_and_filtered_source_keys(tmp_path, monkeypatch, task_id):
    stage_count = 1 if task_id in ('TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnBlender', 'StartCoffeeMachine') else 2
    created, calls, verified = install(monkeypatch, stage_count=stage_count)
    spec, events = plan(), []
    spec['execution']['mimicgen_runtime']['official_subtasks'] = [{}] * stage_count
    provider_id = {'CloseFridgeDrawer': 'robocasa_mimicgen_close_fridge_drawer',
        'OpenFridgeDrawer': 'robocasa_mimicgen_open_fridge_drawer',
        'SlideDishwasherRack': 'robocasa_mimicgen_slide_dishwasher_rack',
        'SlideOvenRack': 'robocasa_mimicgen_slide_oven_rack',
        'SlideToasterOvenRack': 'robocasa_mimicgen_slide_toaster_oven_rack',
        'OpenOven': 'robocasa_mimicgen_open_oven',
        'CloseOven': 'robocasa_mimicgen_close_oven',
        'OpenToasterOvenDoor': 'robocasa_mimicgen_open_toaster_oven_door',
        'CloseToasterOvenDoor': 'robocasa_mimicgen_close_toaster_oven_door',
        'OpenDishwasher': 'robocasa_mimicgen_open_dishwasher',
        'CloseDishwasher': 'robocasa_mimicgen_close_dishwasher',
        'OpenMicrowave': 'robocasa_mimicgen_open_microwave',
        'CloseMicrowave': 'robocasa_mimicgen_close_microwave',
        'OpenStandMixerHead': 'robocasa_mimicgen_open_stand_mixer_head',
        'CloseStandMixerHead': 'robocasa_mimicgen_close_stand_mixer_head',
        'OpenElectricKettleLid': 'robocasa_mimicgen_open_electric_kettle_lid',
        'CloseElectricKettleLid': 'robocasa_mimicgen_close_electric_kettle_lid',
        'TurnOnElectricKettle': 'robocasa_mimicgen_turn_on_electric_kettle',
        'TurnOnSinkFaucet': 'robocasa_mimicgen_turn_on_sink_faucet',
        'TurnOffSinkFaucet': 'robocasa_mimicgen_turn_off_sink_faucet',
        'AdjustWaterTemperature': 'robocasa_mimicgen_adjust_water_temperature',
        'TurnSinkSpout': 'robocasa_mimicgen_turn_sink_spout',
        'TurnOnMicrowave': 'robocasa_mimicgen_turn_on_microwave',
        'TurnOffMicrowave': 'robocasa_mimicgen_turn_off_microwave',
        'OpenBlenderLid': 'robocasa_mimicgen_open_blender_lid',
        'CloseBlenderLid': 'robocasa_mimicgen_close_blender_lid',
        'TurnOnBlender': 'robocasa_mimicgen_turn_on_blender',
        'CoffeeServeMug': 'robocasa_mimicgen_coffee_serve_mug',
        'CoffeeSetupMug': 'robocasa_mimicgen_coffee_setup_mug',
        'StartCoffeeMachine': 'robocasa_mimicgen_start_coffee_machine'}[task_id]
    spec['recipe'].update(id=f'robocasa.{task_id}.mimicgen.v1', task_id=task_id, provider=provider_id)
    spec['execution']['mimicgen_prepared']['interface_name'] = 'MG_' + task_id
    result = provider.generate(spec, tmp_path, lambda kind, **row: events.append((kind, row)))
    assert verified == [spec] and result['accepted_episodes'] == 1
    env = created[0]
    assert env.closed and env.resets == env.forwards == 1 and len(env.actions) == 2
    assert [kw['select_src_per_subtask'] for kind, kw in calls if kind == 'generate'] == [True]
    assert calls[0][1]['seed'] == candidate_seed(17, 0)
    assert calls[0][1]['env_meta']['env_kwargs']['obj_instance_split'] == 'pretrain'
    assert calls[0][1]['camera_names'] == list(provider.CAMERAS)
    assert len([call for call in calls if call[0] == 'generate']) == 1
    metadata, arrays = read_episode(tmp_path, result['candidates'][0]['episode_path'])
    np.testing.assert_array_equal(arrays['command__environment_action'], env.actions)
    assert arrays['command__environment_action'].dtype == arrays['rewards'].dtype == np.float64
    assert arrays['obs__robot0_joint_pos'].ravel().tolist() == [0, 1, 2]
    assert arrays['state__official_obs_object'].ravel().tolist() == [100, 101, 102]
    assert arrays['sim_time_ns'].tolist() == [0, 50_000_000, 100_000_000]
    assert arrays['terminated'].tolist() == [False, True]
    assert arrays['state__native_done'].tolist() == [False, True, False]
    for camera in provider.CAMERAS:
        assert arrays['obs__rgb_' + camera].shape == (3, 128, 128, 3)
        assert arrays['obs__rgb_' + camera][:, 0, 0, 0].tolist() == [0, 1, 2]
    quality, provenance = metadata['quality'], metadata['provenance']
    assert provenance['provider'] == provider_id and provenance['task_id'] == task_id
    assert quality['native_success'] is True and quality['final_native_success'] is False
    # Also covers power-task transient success without simulating kettle cooldown.
    assert quality['official_any_step_success'] is True
    assert provenance['source_demo_keys'] == (['demo_1'] if stage_count == 1 else ['demo_1', 'demo_4'])
    assert provenance['source_demo_labels'] == ([0, 0] if stage_count == 1 else [0, 3])
    assert provenance['new_scene'] is True
    assert provenance['scene']['episode_metadata'] == {'scene_seed': candidate_seed(17, 0)}
    assert provenance['native_success_after_calls'] == [True, False]
    assert events[-1][1]['source_demo_keys'] == result['candidates'][0]['source_demo_keys']
    assert sorted(path.name for path in tmp_path.iterdir()) == ['episodes']
    assert metadata['profile']['command_fields']['environment_action']['units']


def test_failed_candidates_count_and_keep_diagnostics_without_publishing(tmp_path, monkeypatch):
    created, calls, _ = install(monkeypatch, succeeds=False)
    result = provider.generate(plan(), tmp_path, lambda *a, **kw: None)
    assert result['accepted_episodes'] == 0 and result['stopped_reason'] == 'candidate_budget'
    assert [row['reason'] for row in result['candidates']] == ['native_task_failure'] * 2
    assert all(row['steps'] == 2 and row['reward_count'] == 2 and not row['official_any_step_success']
               for row in result['candidates'])
    assert [env.seed for env in created] == [candidate_seed(17, i) for i in range(2)]
    assert all(env.closed for env in created) and not list(tmp_path.iterdir())
    assert len([call for call in calls if call[0] == 'generate']) == 2


def test_resume_uses_candidate_seed_independent_of_skipped_attempts(tmp_path, monkeypatch):
    created, _, _ = install(monkeypatch)
    spec = plan()
    spec['resume'] = dict(completed_indices=[0], accepted_episodes=0)
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert [env.seed for env in created] == [candidate_seed(17, 1)]
    assert result['candidates'][0]['index'] == 1 and created[0].closed


@pytest.mark.parametrize('budget,value,reason,controls', [('max_steps', 1, 'step_budget', 1),
                                                        ('max_bytes', 100, 'byte_budget', 0)])
def test_budget_stops_before_an_extra_control_and_closes(tmp_path, monkeypatch, budget, value, reason, controls):
    created, _, _ = install(monkeypatch)
    spec = plan()
    spec['request'].update({budget: value, 'max_candidates': 1})
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert result['candidates'][0]['reason'] == reason
    assert len(created[0].actions) == controls and created[0].closed
    assert not list(tmp_path.iterdir())


def test_expired_recorder_never_steps_or_resets():
    env = FakeEnv(1)
    recorder = RecordingEnv(env, max_steps=10, max_bytes=1000000, deadline=0)
    with pytest.raises(CandidateStop, match='wall_time_budget'):
        recorder.reset()
    with pytest.raises(CandidateStop, match='wall_time_budget'):
        recorder.step(np.zeros(12))
    assert not env.actions and env.resets == 0


@pytest.mark.parametrize('corruption', ['actions', 'states', 'indices', 'success', 'images'])
def test_official_result_corruption_fails_closed(tmp_path, monkeypatch, corruption):
    created, _, _ = install(monkeypatch, corruption=corruption)
    spec = plan()
    spec['request']['max_candidates'] = 1
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert result['accepted_episodes'] == 0
    assert result['candidates'][0]['reason'] == 'native_execution_error'
    assert created[0].closed and not list(tmp_path.iterdir())


def test_terminal_refresh_cannot_change_controls(tmp_path, monkeypatch):
    created, _, _ = install(monkeypatch, mutate_forward=True)
    spec = plan()
    spec['request']['max_candidates'] = 1
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert 'physical state or controls' in result['candidates'][0]['detail']
    assert created[0].closed and result['accepted_episodes'] == 0


def test_identity_verification_precedes_official_imports(tmp_path, monkeypatch):
    monkeypatch.setattr(provider, 'verify_execution', lambda spec: (_ for _ in ()).throw(ValueError('identity changed')))
    monkeypatch.setattr(provider, '_official_api', lambda: pytest.fail('Official imports preceded identity verification'))
    with pytest.raises(ValueError, match='identity changed'):
        provider.generate(plan(), tmp_path, lambda *a, **kw: None)


@pytest.mark.parametrize('select_per_subtask', [True, False])
@pytest.mark.parametrize('task_id', ['CloseFridgeDrawer', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine', 'PreheatOven', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven'])
def test_config_applies_only_bound_official_pretrain_and_single_candidate_settings(tmp_path, select_per_subtask, task_id):
    original = config()
    original.experiment.generation.select_src_per_subtask = select_per_subtask
    original.experiment.task.kwargs['obj_instance_split'] = 'train'
    original.experiment.source = NS(dataset_path='old', filter_key='100_demos', n=None)
    original.values_unlocked = nullcontext
    external = {'name': task_id, 'type': 'robosuite'}
    updates = []
    original.update = updates.append
    path = tmp_path / 'template.json'
    path.write_text(json.dumps(external))
    execution = plan()['execution']
    execution['mimicgen_runtime']['template']['path'] = str(path)
    factories = []
    def factory(name, *, config_type):
        factories.append((name, config_type))
        return original
    resolved = provider._config(NS(config_factory=factory), execution, 123)
    assert factories == [(task_id, 'robosuite')]
    assert updates == [external]
    assert resolved.experiment.task.kwargs == dict(obj_instance_split='pretrain', layout_ids=-2, style_ids=-2)
    assert resolved.experiment.task.robot is None and resolved.experiment.task.gripper is None
    assert resolved.experiment.source.filter_key is None and resolved.experiment.source.n == 10
    assert resolved.experiment.generation.num_trials == 1 and resolved.experiment.generation.guarantee is False
    assert resolved.experiment.generation.select_src_per_subtask is select_per_subtask
    assert resolved.experiment.generation.transform_first_robot_pose is True
    assert resolved.experiment.generation.interpolate_from_last_target_pose is True
    assert resolved.experiment.seed == 123


@pytest.mark.parametrize('task_id,provider_id', [
    ('SlideToasterOvenRack', 'robocasa_mimicgen_slide_toaster_oven_rack'),
    ('TurnOnStove', 'robocasa_mimicgen_turn_on_stove'),
    ('TurnOffStove', 'robocasa_mimicgen_turn_off_stove'),
    ('PreheatOven', 'robocasa_mimicgen_preheat_oven'),
    ('TurnOnToaster', 'robocasa_mimicgen_turn_on_toaster'),
    ('AdjustToasterOvenTemperature', 'robocasa_mimicgen_adjust_toaster_oven_temperature'),
    ('TurnOnToasterOven', 'robocasa_mimicgen_turn_on_toaster_oven'),
])
def test_template_passes_single_source_selection_and_preserves_repeated_stage_indices(tmp_path, monkeypatch, task_id, provider_id):
    created, calls, _ = install(monkeypatch)
    frozen = config()
    frozen.experiment.generation.select_src_per_subtask = False
    monkeypatch.setattr(provider, '_config', lambda *args: frozen)
    spec = plan()
    spec['recipe'].update(id=f'robocasa.{task_id}.mimicgen.v1', task_id=task_id, provider=provider_id)
    spec['execution']['mimicgen_prepared']['interface_name'] = 'MG_' + task_id
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert result['accepted_episodes'] == 1
    assert [kw['select_src_per_subtask'] for kind, kw in calls if kind == 'generate'] == [False]
    metadata, arrays = read_episode(tmp_path, result['candidates'][0]['episode_path'])
    assert metadata['provenance']['task_id'] == task_id
    assert metadata['provenance']['source_demo_inds'] == [0, 0]
    assert metadata['provenance']['source_demo_keys'] == ['demo_1', 'demo_1']
    assert metadata['provenance']['source_demo_labels'] == [0, 0]
    assert created[0].resets == 1 and len(arrays['command__environment_action']) == 2


@pytest.mark.parametrize('valid_count', [0, 4])
def test_under_five_official_filtered_sources_fail_closed(tmp_path, monkeypatch, valid_count):
    created, calls, _ = install(monkeypatch, valid_count=valid_count)
    spec = plan()
    spec['request']['max_candidates'] = 1
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert result['accepted_episodes'] == 0
    assert result['candidates'][0]['reason'] == 'native_execution_error'
    assert 'at least five' in result['candidates'][0]['detail']
    assert not [call for call in calls if call[0] == 'generate']
    assert created[0].closed and not created[0].actions


def test_resolved_gripper_change_fails_before_generator_controls(tmp_path, monkeypatch):
    created, calls, _ = install(monkeypatch)
    spec = plan()
    spec['request']['max_candidates'] = 1
    spec['execution']['mimicgen_runtime']['resolved_gripper_binding']['robots'][0]['grippers']['right']['dof'] = 2
    result = provider.generate(spec, tmp_path, lambda *a, **kw: None)
    assert result['accepted_episodes'] == 0
    assert 'gripper differs' in result['candidates'][0]['detail']
    assert created[0].closed and created[0].resets == 1 and not created[0].actions
    assert len([call for call in calls if call[0] == 'generate']) == 1


@pytest.mark.parametrize('identifier,task_id', [
    ('robocasa_mimicgen_close_fridge_drawer', 'CloseFridgeDrawer'),
    ('robocasa_mimicgen_open_fridge_drawer', 'OpenFridgeDrawer'),
    ('robocasa_mimicgen_slide_dishwasher_rack', 'SlideDishwasherRack'),
    ('robocasa_mimicgen_slide_oven_rack', 'SlideOvenRack'),
    ('robocasa_mimicgen_slide_toaster_oven_rack', 'SlideToasterOvenRack'),
    ('robocasa_mimicgen_open_oven', 'OpenOven'),
    ('robocasa_mimicgen_close_oven', 'CloseOven'),
    ('robocasa_mimicgen_open_toaster_oven_door', 'OpenToasterOvenDoor'),
    ('robocasa_mimicgen_close_toaster_oven_door', 'CloseToasterOvenDoor'),
    ('robocasa_mimicgen_open_dishwasher', 'OpenDishwasher'),
    ('robocasa_mimicgen_close_dishwasher', 'CloseDishwasher'),
    ('robocasa_mimicgen_open_microwave', 'OpenMicrowave'),
    ('robocasa_mimicgen_close_microwave', 'CloseMicrowave'),
    ('robocasa_mimicgen_open_stand_mixer_head', 'OpenStandMixerHead'),
    ('robocasa_mimicgen_close_stand_mixer_head', 'CloseStandMixerHead'),
    ('robocasa_mimicgen_open_electric_kettle_lid', 'OpenElectricKettleLid'),
    ('robocasa_mimicgen_close_electric_kettle_lid', 'CloseElectricKettleLid'),
    ('robocasa_mimicgen_turn_on_electric_kettle', 'TurnOnElectricKettle'),
    ('robocasa_mimicgen_turn_on_sink_faucet', 'TurnOnSinkFaucet'),
    ('robocasa_mimicgen_turn_off_sink_faucet', 'TurnOffSinkFaucet'),
    ('robocasa_mimicgen_adjust_water_temperature', 'AdjustWaterTemperature'),
    ('robocasa_mimicgen_turn_sink_spout', 'TurnSinkSpout'),
    ('robocasa_mimicgen_turn_on_toaster', 'TurnOnToaster'),
    ('robocasa_mimicgen_adjust_toaster_oven_temperature', 'AdjustToasterOvenTemperature'),
    ('robocasa_mimicgen_turn_on_toaster_oven', 'TurnOnToasterOven'),
    ('robocasa_mimicgen_turn_on_microwave', 'TurnOnMicrowave'),
    ('robocasa_mimicgen_turn_off_microwave', 'TurnOffMicrowave'),
    ('robocasa_mimicgen_turn_on_stove', 'TurnOnStove'),
    ('robocasa_mimicgen_turn_off_stove', 'TurnOffStove'),
    ('robocasa_mimicgen_preheat_oven', 'PreheatOven'),
    ('robocasa_mimicgen_open_blender_lid', 'OpenBlenderLid'),
    ('robocasa_mimicgen_close_blender_lid', 'CloseBlenderLid'),
    ('robocasa_mimicgen_turn_on_blender', 'TurnOnBlender'),
    ('robocasa_mimicgen_coffee_serve_mug', 'CoffeeServeMug'),
    ('robocasa_mimicgen_coffee_setup_mug', 'CoffeeSetupMug'),
    ('robocasa_mimicgen_start_coffee_machine', 'StartCoffeeMachine'),
])
def test_provider_identity_covers_only_its_task_and_shared_implementation(tmp_path, identifier, task_id):
    from local_platform.generation import provider_registry as registry
    entry = registration(identifier)
    assert entry['module'] == 'robocasa_mimicgen_tasks'
    assert ('local_platform/generation/robocasa_mimicgen_sink_source.py' in entry['sources']) == (
        task_id in {'TurnOnSinkFaucet', 'TurnOffSinkFaucet'})
    assert ('local_platform/generation/robocasa_mimicgen_sink_spout_source.py' in entry['sources']) == (
        task_id == 'TurnSinkSpout')
    assert ('local_platform/generation/robocasa_mimicgen_toaster_power_source.py' in entry['sources']) == (
        task_id == 'TurnOnToaster')
    assert ('local_platform/generation/robocasa_mimicgen_microwave_power_source.py' in entry['sources']) == (
        task_id in {'TurnOnMicrowave', 'TurnOffMicrowave'})
    assert ('local_platform/generation/robocasa_mimicgen_stove_source.py' in entry['sources']) == (
        task_id in {'TurnOnStove', 'TurnOffStove'})
    assert ('local_platform/generation/robocasa_mimicgen_blender_lids_source.py' in entry['sources']) == (
        task_id in {'OpenBlenderLid', 'CloseBlenderLid'})
    assert ('local_platform/generation/robocasa_mimicgen_blender_power_source.py' in entry['sources']) == (
        task_id == 'TurnOnBlender')
    assert ('local_platform/generation/robocasa_mimicgen_coffee_source.py' in entry['sources']) == (
        task_id in {'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine'})
    if task_id not in {'OpenStandMixerHead', 'CloseStandMixerHead'}:
        assert 'local_platform/generation/robocasa_mimicgen_stand_mixer_source.py' not in entry['sources']
    assert [name for name in entry['sources']
            if name.startswith('config/generation/robocasa-mimicgen-tasks/') and '/assets/' not in name
            ] == [f'config/generation/robocasa-mimicgen-tasks/{task_id}.json']
    for name in (*registry.COMMON_SOURCES, *entry['sources'],
                 'local_platform/generation/robocasa_mimicgen_tasks.py'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# isolated identity fixture\n')
    path = tmp_path / f'local_platform/generation/providers/{identifier}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry))
    before = registry.code_identity(identifier, tmp_path)
    (tmp_path / 'config/generation/robocasa-mimicgen-tasks/FutureTask.json').write_text('{}')
    (tmp_path / 'config/generation/robocasa-mimicgen-tasks/assets/FutureTask.json').write_text('{}')
    (path.parent / 'future_task.json').write_text('{}')
    assert registry.code_identity(identifier, tmp_path) == before
    selected = tmp_path / f'config/generation/robocasa-mimicgen-tasks/{task_id}.json'
    selected.write_text('# changed selected binding\n')
    assert registry.code_identity(identifier, tmp_path) != before
