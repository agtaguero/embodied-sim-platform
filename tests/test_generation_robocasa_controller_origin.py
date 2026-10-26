"""Source-state restore must replace the bootstrap arm origin without stepping."""
from types import SimpleNamespace, MethodType
import sys

import numpy as np
import pytest

from local_platform.generation.source_replay_robocasa import refresh_controller_origin


def environment(monkeypatch):
    calls = []
    data = SimpleNamespace(time=.5, qpos=np.array([1., -4., .7]),
                           qvel=np.array([.1, .2, .3]))
    for key in ('act', 'ctrl', 'mocap_pos', 'mocap_quat', 'qfrc_applied', 'xfrc_applied', 'userdata'):
        setattr(data, key, np.array([-.0, .125], dtype=np.float64))
    sim = SimpleNamespace(data=data, get_state=lambda: SimpleNamespace(
        flatten=lambda: np.r_[data.time, data.qpos, data.qvel]))
    def forbidden(*args, **kwargs):
        pytest.fail('Origin refresh must not step, reset, sample or render')
    sim.step = sim.step1 = sim.step2 = sim.forward = sim.render = forbidden

    class OperationalSpaceController:
        def update_origin(self, origin_pos, origin_ori):
            calls.append('update_origin')
            self.origin_pos, self.origin_ori = origin_pos, origin_ori
    class CompositeController:
        def get_controller_base_pose(self, controller_name):
            assert controller_name == 'right'
            return data.qpos.copy(), np.array([[0., -1., 0.], [1., 0., 0.], [0., 0., 1.]])
        def update_state(self):
            calls.append('update_state')
            for arm in self.arms:
                position, orientation = self.get_controller_base_pose(controller_name=arm)
                self.part_controllers[arm].update_origin(position, orientation)
    class HybridMobileBase(CompositeController):
        pass
    monkeypatch.setitem(sys.modules, 'robosuite.controllers.composite.composite_controller',
                        SimpleNamespace(CompositeController=CompositeController, HybridMobileBase=HybridMobileBase))
    monkeypatch.setitem(sys.modules, 'robosuite.controllers.parts.arm.osc',
                        SimpleNamespace(OperationalSpaceController=OperationalSpaceController))
    arm = OperationalSpaceController()
    arm.sim, arm.origin_pos, arm.origin_ori = sim, np.array([18., 24., .7]), np.eye(3)
    arm.goal_pos, arm.goal_ori, arm.initial_joint = np.arange(3.), np.eye(3), np.arange(7.)
    arm.reset_goal = arm.update = forbidden
    gripper = SimpleNamespace(current_action=np.array([-.2]), format_action=forbidden)
    composite = HybridMobileBase()
    composite.sim, composite.arms = sim, ['right']
    composite.part_controllers = {'right': arm, 'right_gripper': gripper}
    composite.reset = composite.set_goal = forbidden
    env = SimpleNamespace(sim=sim, robots=[SimpleNamespace(composite_controller=composite)],
                          step=forbidden, reset=forbidden, _get_observations=forbidden)
    return env, composite, arm, calls, (CompositeController, HybridMobileBase, OperationalSpaceController)


def test_mobile_restore_synchronizes_native_origin_once_without_any_other_operation(monkeypatch):
    env, composite, arm, calls, _ = environment(monkeypatch)
    originals = {key: value.tobytes() for key, value in vars(arm).items() if isinstance(value, np.ndarray)}
    gripper = composite.part_controllers['right_gripper'].current_action.tobytes()
    result = refresh_controller_origin(env)
    assert calls == ['update_state', 'update_origin']
    assert arm.origin_pos.tobytes() == env.sim.data.qpos.tobytes()
    assert result['before']['position'] == [18., 24., .7]
    assert result['after']['position'] == [1., -4., .7]
    assert result['calls'] == 1 and result['extra_physics_steps'] == 0
    assert result['state_controls_bitwise_unchanged']
    assert result['goals_grippers_and_nullspace_reset'] is False
    for key in ('goal_pos', 'goal_ori', 'initial_joint'):
        assert getattr(arm, key).tobytes() == originals[key]
    assert composite.part_controllers['right_gripper'].current_action.tobytes() == gripper


@pytest.mark.parametrize('unsupported', ['robot_count', 'composite_type', 'arms', 'composite_sim',
                                          'update_state', 'base_pose', 'arm_type', 'arm_sim', 'update_origin',
                                          'update_state_bound', 'base_pose_bound', 'update_origin_bound'])
def test_unsupported_controller_is_rejected_before_update(monkeypatch, unsupported):
    env, composite, arm, calls, classes = environment(monkeypatch)
    if unsupported == 'robot_count': env.robots.append(env.robots[0])
    elif unsupported == 'composite_type':
        composite.__class__ = type('OtherComposite', (classes[1],), {})
    elif unsupported == 'arms': composite.arms = ['left', 'right']
    elif unsupported == 'composite_sim': composite.sim = object()
    elif unsupported == 'update_state': composite.update_state = lambda: pytest.fail('untrusted method')
    elif unsupported == 'base_pose': composite.get_controller_base_pose = lambda _: pytest.fail('untrusted pose')
    elif unsupported == 'arm_type': arm.__class__ = type('OtherArm', (classes[2],), {})
    elif unsupported == 'arm_sim': arm.sim = object()
    elif unsupported == 'update_origin': arm.update_origin = lambda *args: pytest.fail('untrusted origin')
    elif unsupported == 'update_state_bound': composite.update_state = MethodType(classes[0].update_state, object())
    elif unsupported == 'base_pose_bound': composite.get_controller_base_pose = MethodType(classes[0].get_controller_base_pose, object())
    else: arm.update_origin = MethodType(classes[2].update_origin, object())
    with pytest.raises(ValueError, match='requires one|implementation differs'):
        refresh_controller_origin(env)
    assert calls == []


@pytest.mark.parametrize('field', ['time', 'qpos', 'qvel', 'act', 'ctrl', 'mocap_pos', 'mocap_quat',
                                 'qfrc_applied', 'xfrc_applied', 'userdata', 'signed_zero', 'dtype'])
def test_native_origin_update_cannot_change_physics_or_control_bytes(monkeypatch, field):
    env, composite, arm, _, classes = environment(monkeypatch)
    original = classes[2].update_origin
    def mutate(self, position, orientation):
        original(self, position, orientation)
        if field == 'time': env.sim.data.time += .002
        elif field == 'signed_zero': env.sim.data.ctrl[0] = 0.
        elif field == 'dtype': env.sim.data.ctrl = env.sim.data.ctrl.astype(np.float32)
        else: getattr(env.sim.data, field)[0] += .01
    monkeypatch.setattr(classes[2], 'update_origin', mutate)
    with pytest.raises(ValueError, match='changed physical state or controls'):
        refresh_controller_origin(env)


def test_update_must_actually_store_the_current_native_base_pose(monkeypatch):
    env, _, _, _, classes = environment(monkeypatch)
    monkeypatch.setattr(classes[2], 'update_origin', lambda *args: None)
    with pytest.raises(ValueError, match='differs from current native base pose'):
        refresh_controller_origin(env)


def test_nonfinite_current_pose_is_rejected_before_update(monkeypatch):
    env, _, _, calls, _ = environment(monkeypatch)
    env.sim.data.qpos[0] = np.nan
    with pytest.raises(ValueError, match='base pose is invalid'):
        refresh_controller_origin(env)
    assert calls == []
