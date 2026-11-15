"""Regression for native step caches disagreeing with the saved physical state."""
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.libero_shared.replay import observation_frame, step_current_frame


def environment(*, stale_success=True, current_success=False, horizon=False):
    calls = []
    data = SimpleNamespace(time=0., qpos=np.array([0.]), cached_position=0., contact=stale_success)
    native = SimpleNamespace(done=horizon)
    sim = SimpleNamespace(data=data)
    env = SimpleNamespace(sim=sim, env=native)

    def step(command):
        calls.append(('step', command))
        data.time += .05
        data.qpos[0] = 1.
        return {'stale': True}, float(stale_success), stale_success, {}

    def forward():
        calls.append(('forward', None))
        data.cached_position = data.qpos[0]
        data.contact = current_success

    def refresh():
        calls.append(('metadata', None))
        assert data.cached_position == data.qpos[0]

    def observations(*, force_update=False):
        calls.append(('observations', force_update))
        assert force_update
        rgb = np.full((128, 128, 3), int(data.cached_position), dtype=np.uint8)
        return {'agentview_image': rgb, 'robot0_eye_in_hand_image': rgb.copy(),
                'robot0_eef_pos': np.full(3, data.cached_position), 'robot0_joint_pos': data.qpos.copy()}

    def success():
        calls.append(('success', None))
        return data.contact

    def reward(command):
        calls.append(('reward', command))
        return 2.5 if data.contact else 0.

    env.step = step
    sim.forward = forward
    env._post_process = refresh
    native._get_observations = observations
    env.check_success = success
    native.reward = reward
    env.get_sim_state = lambda: np.array([data.time, *data.qpos])
    return env, calls


@pytest.mark.parametrize('stale_success,current_success', [(True, False), (False, True)])
def test_current_contact_controls_success_reward_and_same_frame_observations(stale_success, current_success):
    env, calls = environment(stale_success=stale_success, current_success=current_success)
    command = np.array([.1, .2, .3, .4, .5, .6, -.7], dtype=np.float64)
    original_bytes = command.tobytes()
    obs, reward, success, truncated = step_current_frame(env, command)
    assert [name for name, _ in calls] == ['step', 'forward', 'metadata', 'observations', 'success', 'reward']
    assert calls[0][1] is command and calls[-1][1] is command
    assert command.dtype == np.float64 and command.tobytes() == original_bytes
    assert success is current_success and reward == (2.5 if current_success else 0.)
    assert not truncated  # Old wrapper done=True must not become a false horizon.
    frame = observation_frame(env, obs)
    np.testing.assert_array_equal(frame['state__mujoco_flattened'], [.05, 1.])
    np.testing.assert_array_equal(frame['obs__eef_pos'], np.ones(3))
    assert np.all(frame['obs__rgb_agentview'] == 1) and np.all(frame['obs__rgb_robot0_eye_in_hand'] == 1)


@pytest.mark.parametrize('current_success,truncated', [(False, True), (True, False)])
def test_native_horizon_is_separate_from_refreshed_task_success(current_success, truncated):
    env, _ = environment(stale_success=False, current_success=current_success, horizon=True)
    assert step_current_frame(env, np.zeros(7))[-1] is truncated


def test_refresh_cannot_silently_integrate_an_extra_physics_step():
    env, _ = environment()
    env.sim.forward = lambda: setattr(env.sim.data, 'time', env.sim.data.time + .002)
    # Avoid failing the fixture's pose assertion before the explicit clock guard.
    env._post_process = lambda: None
    with pytest.raises(ValueError, match='advanced simulation time'):
        step_current_frame(env, np.zeros(7))


@pytest.mark.parametrize('stage', ['forward', 'metadata', 'observations'])
def test_failed_refresh_never_falls_back_to_stale_success_or_observations(stage):
    env, calls = environment()
    def fail(*args, **kwargs):
        raise RuntimeError('refresh failed')
    if stage == 'forward':
        env.sim.forward = fail
    elif stage == 'metadata':
        env._post_process = fail
    else:
        env.env._get_observations = fail
    with pytest.raises(RuntimeError, match='refresh failed'):
        step_current_frame(env, np.zeros(7))
    assert len([name for name, _ in calls if name == 'step']) == 1
    assert not any(name == 'success' for name, _ in calls)


def test_original_two_source_provider_rejects_missing_or_changed_renderer_before_native_import(monkeypatch, tmp_path):
    from local_platform.generation import source_replay_libero as provider
    monkeypatch.setattr(provider, 'verify_source', lambda _: pytest.fail('Renderer gate must run first'))
    with pytest.raises(KeyError, match='software_rendering'):
        provider.generate({'execution': {}}, tmp_path, lambda *a, **kw: None)
    def reject(expected):
        assert expected == {'driver': 'changed'}
        raise ValueError('Software rendering driver differs from the frozen plan')
    monkeypatch.setattr(provider, 'configure_renderer', reject)
    with pytest.raises(ValueError, match='driver differs'):
        provider.generate({'execution': {'software_rendering': {'driver': 'changed'}}}, tmp_path, lambda *a, **kw: None)


def test_original_two_catalog_recipes_freeze_explicit_software_renderer(monkeypatch, tmp_path):
    from local_platform.generation import catalog, source_replay, libero_software_renderer
    from local_platform.runners import libero
    sources = [s for s in source_replay.definitions() if s['benchmark_id'] == 'libero']
    assert len(sources) == 2
    recipe_ids = [f"libero.{s['task_id'].replace('/', '.')}.source_replay.v1" for s in sources]
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'python': '/fixed/python', 'source_path': '/fixed/source',
                        'available': True, 'reason': '', 'versions': {}, 'python_version': '3.10'})
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    monkeypatch.setattr(source_replay, 'source_identity', lambda *a, **kw: {'episodes': [{'key': 'demo_0'}]})
    monkeypatch.setattr(libero, 'source_identity', lambda *a: {'source_path': '/fixed/source'})
    expected = {'environment': {'MUJOCO_EGL_DEVICE_ID': '2'}, 'required_renderer': 'llvmpipe', 'driver_files': {'fixed': 'sha'}}
    monkeypatch.setattr(libero_software_renderer, 'identity', lambda: expected)
    items = catalog.get_catalog({}, recipe_ids=recipe_ids)['items']
    assert len(items) == 2
    assert all(item['execution']['software_rendering'] == expected for item in items)
