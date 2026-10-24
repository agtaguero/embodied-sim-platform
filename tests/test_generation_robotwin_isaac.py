"""Original Aloha PhysX timing, force ownership and engine-specific admission."""
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.robotwin_port_isaacsim import IsaacEngine, initial_state_errors, profile


class Tensor:
    def __init__(self, values):
        self.values = np.asarray(values)

    def numpy(self):
        return self.values


class Arm:
    def __init__(self):
        self.calls = []
        self.gravity = np.arange(38)[None].astype(float)
        self.coriolis = np.ones((1, 38))

    def set_dof_position_targets(self, values, **kwargs):
        self.calls.append(('position', values.copy(), kwargs))

    def set_dof_velocity_targets(self, values, **kwargs):
        self.calls.append(('velocity', values.copy(), kwargs))

    def get_dof_gravity_compensation_forces(self):
        return Tensor(self.gravity)

    def get_dof_coriolis_and_centrifugal_compensation_forces(self):
        return Tensor(self.coriolis)

    def set_dof_efforts(self, values, **kwargs):
        self.calls.append(('efforts', values.copy(), kwargs))


class Manager:
    def __init__(self):
        self.count = 3
        self.time = .012

    def step(self, *, steps, update_fabric):
        self.count += steps
        self.time += steps*.004

    def get_num_physics_steps(self):
        return self.count

    def get_simulation_time(self):
        return self.time


def engine():
    value = IsaacEngine.__new__(IsaacEngine)
    value.arm, value.manager = Arm(), Manager()
    value.indices = list(reversed(range(38)))
    value.session = SimpleNamespace(rgb=False)
    value.origin, value.origin_steps, value.steps = .012, 3, 0
    return value


def test_each_native_drive_executes_once_with_current_target_engine_bias():
    value = engine()
    q, dq = np.arange(38, dtype=np.float32), np.linspace(-1, 1, 38, dtype=np.float32)
    original_q, original_dq = q.copy(), dq.copy()
    first = value.step(q, dq)
    assert value.steps == 1 and value.manager.count == 4
    assert first.shape == (1, 38)
    np.testing.assert_array_equal(first[0], np.arange(38, 0, -1))
    np.testing.assert_array_equal(value.arm.calls[0][1], q[None])
    np.testing.assert_array_equal(value.arm.calls[1][1], dq[None])
    np.testing.assert_array_equal(value.arm.calls[2][1], first)
    assert all(call[2]['dof_indices'] == value.indices for call in value.arm.calls)
    value.arm.gravity += 10
    second = value.step(q, dq)
    np.testing.assert_array_equal(second, first+10)
    np.testing.assert_array_equal(q, original_q)
    np.testing.assert_array_equal(dq, original_dq)


@pytest.mark.parametrize('layout', [(1, 44), (38,), (2, 38)])
def test_floating_or_ambiguous_force_layout_cannot_be_applied(layout):
    value = engine()
    value.arm.gravity = np.zeros(layout)
    with pytest.raises(RuntimeError, match='layout'):
        value.step(np.zeros(38), np.zeros(38))
    assert value.steps == 0 and all(item[0] != 'efforts' for item in value.arm.calls)


def test_hidden_physics_advance_is_detected():
    value = engine()
    value.manager.count += 1
    with pytest.raises(RuntimeError, match='counter/time'):
        value.step(np.zeros(38), np.zeros(38))


def test_profile_distinguishes_source_evidence_and_actual_physx_force():
    source = {'command_fields': {'joint_drive_position': {'meaning': 'positions'},
                                  'joint_drive_velocity': {'meaning': 'velocities'}}, 'tcp_frame': {}}
    result = profile(source)
    assert result['backend_id'] == 'isaacsim'
    assert result['physics_frequency_hz'] == 250 and result['physics_substeps_per_source_drive'] == 1
    assert result['command_fields']['target_passive_force']['chunk_shape'] == [15, 1, 38]
    assert 'not applied' in result['command_fields']['source_feedforward_force']['meaning']
    assert 'target_passive_force' not in source['command_fields']


@pytest.mark.parametrize('native_frame', ['body', 'incorrect_principal'])
def test_physx_com_inertia_is_already_in_body_frame(native_frame):
    import mujoco
    value = engine()
    quaternion = np.array([np.cos(np.pi/8), 0, 0, np.sin(np.pi/8)])
    rotation = np.empty(9)
    mujoco.mju_quat2Mat(rotation, quaternion)
    rotation = rotation.reshape(3, 3)
    principal = np.array([1., 2., 3.])
    body_tensor = rotation @ np.diag(principal) @ rotation.T
    actual = body_tensor if native_frame == 'body' else np.diag(principal)
    names = [f'body{i}' for i in range(54)]
    model = SimpleNamespace(body=lambda name: SimpleNamespace(id=int(name[4:])),
                            body_mass=np.ones(54), body_ipos=np.zeros((54, 3)),
                            body_inertia=np.tile(principal, (54, 1)),
                            body_iquat=np.tile(quaternion, (54, 1)))
    value.kin = SimpleNamespace(model=model, mj=mujoco)
    value.arm.link_names = names
    value.arm.get_link_masses = lambda: Tensor(np.ones((1, 54)))
    value.arm.get_link_coms = lambda: (Tensor(np.zeros((1, 54, 3))), Tensor(np.tile(quaternion, (1, 54, 1))))
    value.arm.get_link_inertias = lambda: Tensor(np.tile(actual.ravel(order='F'), (1, 54, 1)))
    value.arm.get_link_enabled_gravities = lambda: Tensor(np.ones((1, 54), dtype=bool))
    if native_frame == 'body':
        value._check_physics_assets()
        np.testing.assert_allclose(value.measured_assets['inertia_tensor_kg_m2'][0], body_tensor)
    else:
        with pytest.raises(RuntimeError, match='inertias'):
            value._check_physics_assets()


def test_initial_pose_comparison_preserves_equivalent_quaternion_signs():
    source = {'obs__joint_position': np.zeros((1, 38)), 'obs__joint_velocity': np.zeros((1, 38)),
              'state__object_velocity_world': np.zeros((1, 2, 6)),
              'state__object_pose_world_wxyz': np.array([[[.1, .2, .3, 1, 0, 0, 0], [.4, .5, .6, 1, 0, 0, 0]]]),
              'state__robot_base_pose_wxyz': np.array([[[0, -.65, 0, .7071067811865476, 0, 0, .7071067811865476]]])}
    actual = {key: value[0].copy() for key, value in source.items()}
    for key in ('state__object_pose_world_wxyz', 'state__robot_base_pose_wxyz'):
        actual[key][..., 3:] *= -1
    assert max(initial_state_errors(actual, source).values()) == 0
    assert actual['state__object_pose_world_wxyz'][0, 3] == -1
    actual['state__object_pose_world_wxyz'][0, 0] += .01
    assert initial_state_errors(actual, source)['state__object_pose_world_wxyz'] == pytest.approx(.01)
