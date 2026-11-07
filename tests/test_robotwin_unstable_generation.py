"""Official initialization rejection boundaries without a native engine."""
import random
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from local_platform.generation import native as loop
from local_platform.generation import native_robotwin as recorder
from local_platform.generation import native_robotwin_semantic as semantic
from local_platform.generation import native_augmentation_robotwin as augmentation


@pytest.fixture
def official(tmp_path, monkeypatch):
    name = 'envs.utils.create_actor'
    path = tmp_path / 'envs/utils/create_actor.py'
    path.parent.mkdir(parents=True)
    path.write_text('class UnStableError(Exception):\n    pass\n')
    module = ModuleType(name)
    module.__file__ = str(path)
    exec(compile(path.read_text(), str(path), 'exec'), module.__dict__)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def test_exception_type_requires_verified_module_origin(tmp_path, official, monkeypatch):
    assert recorder._unstable_error_type(tmp_path) is official.UnStableError
    official.__file__ = str(tmp_path / 'elsewhere.py')
    with pytest.raises(RuntimeError, match='different native checkout'):
        recorder._unstable_error_type(tmp_path)
    official.__file__ = str(tmp_path / 'envs/utils/create_actor.py')
    official.UnStableError = type('UnStableError', (Exception,), {})
    with pytest.raises(RuntimeError, match='native declaration'):
        recorder._unstable_error_type(tmp_path)


def harness(tmp_path, monkeypatch, official, provider=recorder, mode='unstable_setup_once'):
    from local_platform.runners import robotwin, robocasa
    environments, calls, events = [], [], []
    same_name = type('UnStableError', (Exception,), {})
    subclass = type('DerivedUnstable', (official.UnStableError,), {})
    class Scene:
        def __init__(self): self.steps = 0
        def step(self): self.steps += 1
        def get_timestep(self): return .004
        def get_all_actors(self): return []
    class Env:
        def __init__(self):
            self.number = len(environments); self.closed = False
            environments.append(self)
            if mode == 'constructor' and self.number == 0:
                raise official.UnStableError('constructor is outside setup')
            self.scene = Scene(); self.robot = object(); self.plan_success = True; self.done = False
        def setup_demo(self, **args):
            calls.append(args)
            if self.number == 0 or mode == 'unstable_setup_always':
                if mode in {'unstable_setup_once', 'unstable_setup_always', 'cleanup'}:
                    raise official.UnStableError('objects unstable: ' + 'bottle ' * 200)
                if mode == 'same_name': raise same_name('unrelated exception with same name')
                if mode == 'subclass': raise subclass('unreviewed subclass')
                if mode == 'unknown': raise RuntimeError('setup implementation error')
        def play_once(self):
            if mode == 'unstable_play' and self.number == 0:
                raise official.UnStableError('runtime task failure, outside initialization')
            self.scene.step(); self.done = True
        def check_success(self): return self.done
        def planned_joints_legal(self): return True, 0.
        def close_env(self, **kwargs):
            self.closed = True
            if mode == 'cleanup' and self.number == 0: raise RuntimeError('cleanup failed')
    joint = SimpleNamespace(type='revolute', get_name=lambda: 'joint1', get_drive_mode=lambda: 'force',
        get_stiffness=lambda: 1000., get_damping=lambda: 200., get_force_limit=lambda: 1e30)
    entity = SimpleNamespace(get_active_joints=lambda: [joint])
    task = 'place_container_plate' if provider is semantic else 'stack_blocks_two'
    module = ModuleType('envs.' + task); setattr(module, task, Env)
    monkeypatch.setitem(sys.modules, 'envs.' + task, module)
    identity = {'source_path': str(tmp_path), 'revision': 'fixed', 'registry_sha256': 'fixed', 'assets': {}}
    monkeypatch.setattr(robotwin, 'source_identity', lambda p: identity)
    monkeypatch.setattr(robotwin, 'asset_reason', lambda *a: '')
    monkeypatch.setattr(robotwin, '_configuration', lambda *a: ({}, 'aloha-agilex'))
    monkeypatch.setattr(robocasa, 'catalog', lambda *a: {'tasks': [{'id': task, 'native_id': task}]})
    monkeypatch.setattr(provider, '_activate', lambda *a: None)
    monkeypatch.setattr(provider, 'robot_entities', lambda robot: [entity])
    monkeypatch.setattr(provider, 'drive_command', lambda entities: {
        k: np.zeros(1, np.float32) for k in ('joint_drive_position', 'joint_drive_velocity', 'feedforward_force')})
    monkeypatch.setattr(provider, 'observation_frame', lambda env, *a: {
        'obs__rgb': np.full((2, 2, 3), int(env.done), np.uint8),
        'obs__joint_position': np.asarray([int(env.done)], np.float32)})
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True)))
    core = SimpleNamespace(__version__='test')
    monkeypatch.setitem(sys.modules, 'sapien', SimpleNamespace(core=core))
    monkeypatch.setitem(sys.modules, 'sapien.core', core)
    # Exercise the real candidate loop and publication writer, with only the
    # optional Torch RNG wrapper absent from this CPU-only test runtime.
    monkeypatch.setattr(provider, 'generation_loop', lambda spec, out, emit, run, **kw:
                        loop.generation_loop(spec, out, emit, run))
    recipe = dict(id=f'robotwin.{task}.clean.script.v1', task_id=task, method='SCRIPT_PLANNER',
                  provider='robotwin_expert', release='1.0.0', robot_id='aloha-agilex',
                  control_mode='native_dense_joint_position_velocity')
    if provider is semantic:
        recipe.update(id=f'robotwin.{task}.randomized.script.v1', provider=semantic.PROVIDER,
                      release='1.1.0', benchmark_id='robotwin', backend_id='sapien',
                      sampling_preset='randomized', robotwin_task_config='randomized')
    if provider is augmentation:
        recipe.update(method='DEMO_AUGMENT', robotwin_task_config='clean', provider='robotwin_native_augmentation')
        source_meta = {'provenance': {'source': identity, 'seed': 123, 'candidate_index': 7}}
        monkeypatch.setattr(provider, 'load_source', lambda *a: (source_meta, {}))
        monkeypatch.setattr(provider, 'dense_commands', lambda *a: ({}, []))
        monkeypatch.setattr(provider, 'isolated_seed', lambda seed, torch: loop.isolated_seed(seed))
    spec = {'sha256': 'a' * 64, 'recipe': recipe,
            'request': {'target_episodes': 1, 'max_candidates': 2, 'max_steps': 10, 'max_bytes': 1000000,
                        'max_wall_seconds': 30, 'seed': 42, 'split': 'TRAIN'},
            'execution': {'source_path': str(tmp_path), 'cache_root': str(tmp_path / 'cache')}}
    emit = lambda kind, **values: events.append((kind, values))
    return spec, environments, calls, events, emit


def test_official_setup_rejection_continues_with_next_seed_and_releases_scene(tmp_path, monkeypatch, official):
    spec, envs, calls, events, emit = harness(tmp_path, monkeypatch, official)
    before = __import__('pathlib').Path.cwd()
    result = recorder.generate(spec, tmp_path / 'output', emit)
    assert __import__('pathlib').Path.cwd() == before
    assert [(r['status'], r.get('reason')) for r in result['candidates']] == [
        ('rejected', 'unstable_initial_scene'), ('accepted', None)]
    assert result['accepted_episodes'] == 1 and result['stopped_reason'] == 'target_reached'
    assert [c['seed'] for c in calls] == [loop.candidate_seed(42, i) for i in (0, 1)]
    assert all(env.closed for env in envs)
    assert sorted(p.name for p in (tmp_path / 'output/episodes').iterdir()) == [
        'candidate-000001.json', 'candidate-000001.npz']
    diagnostics = [v for kind, v in events if kind == 'diagnostic']
    assert len(diagnostics) == 1 and diagnostics[0]['phase'] == 'setup_demo'
    assert diagnostics[0]['candidate_id'] == 'candidate-000000'
    assert diagnostics[0]['error_type'] == 'UnStableError' and len(diagnostics[0]['detail']) == 1000
    assert [kind for kind, _ in events].count('progress') == 2  # adjust guard boundary unchanged
    assert [kind for kind, _ in events].count('candidate') == 2


@pytest.mark.parametrize('mode', ['same_name', 'subclass', 'unknown', 'unstable_play', 'constructor', 'cleanup'])
def test_other_exceptions_remain_native_execution_errors(tmp_path, monkeypatch, official, mode):
    spec, envs, calls, events, emit = harness(tmp_path, monkeypatch, official, mode=mode)
    result = recorder.generate(spec, tmp_path / 'output', emit)
    first = result['candidates'][0]
    assert first['status'] == 'rejected' and first['reason'] == 'native_execution_error'
    assert 'detail' in first and 'error_type' in first
    assert result['accepted_episodes'] == 1  # fatal for qualification, loop behavior is unchanged
    assert all(env.closed for env in envs if hasattr(env, 'scene'))
    assert not (tmp_path / 'output/episodes/candidate-000000.json').exists()


@pytest.mark.parametrize('provider', [recorder, semantic, augmentation])
def test_all_official_generation_setup_sites_reject_without_training_episode(tmp_path, monkeypatch, official, provider):
    spec, envs, calls, events, emit = harness(tmp_path, monkeypatch, official, provider, 'unstable_setup_always')
    before_cwd = __import__('pathlib').Path.cwd()
    before_random = random.getstate(); before_numpy = np.random.get_state()
    result = provider.generate(spec, tmp_path / 'output', emit)
    assert result['accepted_episodes'] == 0 and result['stopped_reason'] == 'candidate_budget'
    assert [r['reason'] for r in result['candidates']] == ['unstable_initial_scene'] * 2
    assert all(env.closed for env in envs)
    assert not (tmp_path / 'output/episodes').exists()
    assert __import__('pathlib').Path.cwd() == before_cwd and random.getstate() == before_random
    after_numpy = np.random.get_state()
    assert before_numpy[0] == after_numpy[0] and before_numpy[2:] == after_numpy[2:]
    np.testing.assert_array_equal(before_numpy[1], after_numpy[1])
    if provider is augmentation:
        assert all(call['seed'] == 123 and call['now_ep_num'] == 7 for call in calls)


def test_successful_setup_keeps_original_arguments_and_returns_no_diagnostic(official):
    calls, events = [], []
    env = SimpleNamespace(setup_demo=lambda **args: calls.append(args))
    recorder._setup_demo(env, official.UnStableError, lambda *a, **kw: events.append((a, kw)),
                         4, seed=123, now_ep_num=5, is_test=False)
    assert calls == [{'seed': 123, 'now_ep_num': 5, 'is_test': False}]
    assert events == []


@pytest.mark.parametrize('provider', [recorder, semantic])
@pytest.mark.parametrize('binding', ['explicit_cache', 'runtime_root', 'repository_default'])
def test_cache_location_does_not_depend_on_source_directory_depth(tmp_path, monkeypatch, official, provider, binding):
    spec, envs, calls, events, emit = harness(tmp_path, monkeypatch, official, provider, 'unstable_setup_always')
    spec['execution']['runtime_root'] = str(tmp_path / 'separate-runtime-root')
    if binding == 'explicit_cache':
        expected = tmp_path / 'explicit-cache'
        spec['execution']['cache_root'] = str(expected)
    else:
        spec['execution'].pop('cache_root')
        expected = tmp_path / 'separate-runtime-root/.cache'
        if binding == 'repository_default':
            spec['execution'].pop('runtime_root')
            expected = Path(provider.__file__).resolve().parents[2] / '.cache'
    observed = []
    monkeypatch.setattr(provider, '_activate', lambda source, cache: observed.append((source, cache)))
    provider.generate(spec, tmp_path / 'output', emit)
    assert observed == [(tmp_path, expected)]
