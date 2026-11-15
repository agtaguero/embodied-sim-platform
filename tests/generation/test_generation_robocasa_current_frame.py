"""Prevent cached successes / sensors and duplicate fixture side effects."""
from types import SimpleNamespace
import sys

import numpy as np
import pytest

from local_platform.generation.robocasa_shared.replay import observation_frame, step_current_frame


def environment(*, current_success=True, stale_success=False, horizon=False):
    calls = []
    data = SimpleNamespace(time=0., qpos=np.array([0.]), qvel=np.array([0.]),
                           ctrl=np.array([.25]), cached_position=0., contact=stale_success)
    sim = SimpleNamespace(data=data, get_state=lambda:SimpleNamespace(
        flatten=lambda:np.array([data.time, *data.qpos, *data.qvel])))
    env = SimpleNamespace(sim=sim, done=horizon)
    def step(command):
        calls.append(('step', command))
        data.time += .05
        # A native fixture update may change qpos after integration. The final
        # refresh must use this state, not its earlier integrated or cached pose.
        data.qpos[0] = 2.
        return {'robot0_joint_pos':np.array([-1.])}, float(stale_success), not horizon, {}
    def forward():
        calls.append(('forward', None))
        data.cached_position = data.qpos[0]
        data.contact = current_success
    def observations(*, force_update=False):
        calls.append(('observations', force_update))
        assert force_update
        return {'robot0_joint_pos':data.qpos.copy(), 'robot0_eef_pos':np.full(3, data.cached_position)}
    def success():
        calls.append(('success', None))
        return data.contact
    def reward(command):
        calls.append(('reward', command))
        return 3. if data.contact else 0.
    def forbidden_update():
        raise AssertionError('Whole-scene update_state must not run twice')
    env.step, sim.forward = step, forward
    env._get_observations, env._check_success, env.reward = observations, success, reward
    env.update_state = forbidden_update
    sim.render = lambda **kwargs:np.full((128,128,3),int(data.cached_position),np.uint8)
    return env, calls


@pytest.mark.parametrize('current_success', [False, True])
def test_fresh_success_reward_rgb_and_proprio_use_same_final_state(current_success):
    env,calls = environment(current_success=current_success, stale_success=not current_success)
    command = np.arange(12,dtype=np.float64)+.12345678912345
    before = command.tobytes()
    obs,reward,done,success = step_current_frame(env,command)
    assert [name for name,_ in calls] == ['step','forward','observations','success','reward']
    assert calls[0][1] is command and calls[-1][1] is command
    assert command.dtype == np.float64 and command.tobytes() == before
    assert success is current_success and reward == (3. if current_success else 0.)
    assert done is False  # Discard the stale return value; use actual env.done.
    frame = observation_frame(env,obs,native_done=done)
    np.testing.assert_array_equal(frame['state__mujoco_flattened'],[.05,2.,0.])
    assert np.all(frame['obs__rgb_robot0_agentview_left']==2)
    np.testing.assert_array_equal(frame['obs__robot0_eef_pos'],[2.,2.,2.])


def install_drawer(monkeypatch, env, *, override=False):
    class Drawer:
        def update_state(self, environment):
            environment.region_position = environment.sim.data.cached_position
    monkeypatch.setitem(sys.modules,'robocasa.models.fixtures.cabinets',SimpleNamespace(Drawer=Drawer))
    if override:
        class OtherDrawer(Drawer):
            def update_state(self, environment):
                environment.region_position = -1
        drawer = OtherDrawer()
    else:
        drawer = Drawer()
    cls = type('PickPlaceCounterToDrawer',(),{})
    result = cls()
    result.__dict__.update(env.__dict__)
    result.drawer = drawer
    return result,Drawer


def test_only_selected_pinned_drawer_metadata_is_refreshed_after_forward(monkeypatch):
    env,calls=environment()
    env,Drawer=install_drawer(monkeypatch,env)
    step_current_frame(env,np.zeros(12))
    assert env.region_position==2.
    assert len([x for x in calls if x[0]=='step'])==1


def test_overridden_drawer_refresh_cannot_change_reviewed_semantics(monkeypatch):
    env,_=environment()
    env,_=install_drawer(monkeypatch,env,override=True)
    with pytest.raises(ValueError,match='implementation differs'):
        step_current_frame(env,np.zeros(12))


def test_instance_drawer_method_override_is_also_rejected(monkeypatch):
    env,_=environment()
    env,_=install_drawer(monkeypatch,env)
    env.drawer.update_state=lambda environment:None
    with pytest.raises(ValueError,match='implementation differs'):
        step_current_frame(env,np.zeros(12))


def test_other_tasks_do_not_repeat_any_fixture_update():
    env,_=environment()
    env.drawer=SimpleNamespace(update_state=lambda environment:pytest.fail('Unexpected drawer refresh'))
    step_current_frame(env,np.zeros(12))


@pytest.mark.parametrize('field',['qpos','ctrl','time'])
def test_drawer_metadata_refresh_must_not_change_physics_or_controls(monkeypatch,field):
    env,_=environment()
    env,Drawer=install_drawer(monkeypatch,env)
    def mutate(self,env):
        if field=='time':env.sim.data.time+=.002
        else:getattr(env.sim.data,field)[0]+=.01
    monkeypatch.setattr(Drawer,'update_state',mutate)
    with pytest.raises(ValueError,match='changed physical state or controls'):
        step_current_frame(env,np.zeros(12))


@pytest.mark.parametrize('stage',['forward','observations','reward'])
def test_refresh_failure_does_not_replay_command_or_accept_old_values(stage):
    env,calls=environment()
    def fail(*args,**kwargs):raise RuntimeError('current refresh failed')
    if stage=='forward':env.sim.forward=fail
    elif stage=='observations':env._get_observations=fail
    else:env.reward=fail
    with pytest.raises(RuntimeError,match='current refresh failed'):
        step_current_frame(env,np.zeros(12))
    assert len([x for x in calls if x[0]=='step'])==1


@pytest.mark.parametrize('field',['time','qpos','ctrl'])
def test_forward_must_not_integrate_or_change_control(field):
    env,_=environment()
    def corrupt_forward():
        if field=='time':env.sim.data.time+=.002
        else:getattr(env.sim.data,field)[0]+=.01
    env.sim.forward=corrupt_forward
    with pytest.raises(ValueError,match='changed physical state or controls'):
        step_current_frame(env,np.zeros(12))
