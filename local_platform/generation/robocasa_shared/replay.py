"""Exact native RoboCasa replay and observation shared by registered source families."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from ..native import CandidateStop
from local_platform.native.environment import allowed_environment

PERMUTATION = (5, 6, 7, 8, 9, 10, 11, 0, 1, 2, 3, 4)
CAMERAS = ('robot0_agentview_left', 'robot0_eye_in_hand')
SUITE_REVISION = '5ce6643f3092639d08f7b0f90ed1c6a84f50552c'


@contextmanager
def replay_object_scratch(runtime_root):
    """Official replay uses a verified source tree, without a MimicGen mount descriptor."""
    from robocasa.models.objects.objects import MJCFObject
    from robocasa.utils import env_utils

    from local_platform.robocasa_assets import TREES
    from .object_scratch import object_factory

    if env_utils.MJCFObject is not MJCFObject:
        raise ValueError("Unexpected RoboCasa object constructor during official replay")
    objects = Path(runtime_root) / TREES["robocasa"] / "objects"
    if not objects.is_dir() or objects.resolve(strict=True) != objects:
        raise ValueError("Expected the registered RoboCasa object directory")
    # Only this isolated worker imports the upstream loader. Restore it even
    # when reset_to fails after creating the postprocessed sibling XML.
    with TemporaryDirectory(prefix="robocasa-replay-") as scratch:
        env_utils.MJCFObject = object_factory(MJCFObject, objects, scratch)
        try:
            yield
        finally:
            env_utils.MJCFObject = MJCFObject


def runtime_identity(runtime_root):
    from local_platform.runners.robocasa import verified_source
    root = Path(runtime_root)
    casa = verified_source('robocasa', root/'.runtimes/sources/robocasa-source')
    suite = root/'.runtimes/sources/robocasa-robosuite-source'
    def git(*args):
        return subprocess.check_output(['git','-C',str(suite),*args], text=True, stderr=subprocess.PIPE, timeout=30, env=allowed_environment()).strip()
    if git('rev-parse','HEAD') != SUITE_REVISION or git('status','--porcelain','--untracked-files=no'):
        raise ValueError('RoboCasa replay requires the fixed clean Robosuite source')
    return dict(robocasa=casa, robosuite=dict(source_path=str(suite), revision=SUITE_REVISION, tracked_source_clean=True))


def native_actions(raw):
    if raw.dtype != np.float64 or raw.ndim != 2 or raw.shape[1] != 12 or not np.isfinite(raw).all():
        raise ValueError('RoboCasa requires original finite float64 12-column commands')
    return np.ascontiguousarray(raw[:, PERMUTATION])


def observation_frame(env, obs, *, native_done=False):
    before = np.asarray(env.sim.get_state().flatten()).copy()
    frame = {'state__mujoco_flattened': before,
             'state__native_success':np.asarray(bool(env._check_success())),
             'state__native_done':np.asarray(bool(native_done))}
    for camera in CAMERAS:
        image = env.sim.render(width=128, height=128, camera_name=camera)
        if image.dtype != np.uint8 or image.shape != (128,128,3):
            raise ValueError('Native RoboCasa RGB layout differs')
        frame['obs__rgb_'+camera] = np.ascontiguousarray(image[::-1])
    for key in ('robot0_joint_pos','robot0_joint_vel','robot0_eef_pos','robot0_eef_quat',
                'robot0_gripper_qpos','robot0_gripper_qvel','robot0_base_pos','robot0_base_quat'):
        if key in obs:
            frame['obs__'+key] = np.asarray(obs[key]).copy()
    if not np.array_equal(before, env.sim.get_state().flatten()):
        raise ValueError('Native rendering changed physical time or state')
    return frame


def refresh_controller_origin(env):
    """Refresh only the pinned arm reference frame after source reset_to/forward.

    The wheeled robot deliberately skips this composite update in control().
    A source qpos restore can therefore leave the arm origin at the bootstrap
    base pose. Do not reset goals, grippers, nullspace joints or the controller.
    """
    from robosuite.controllers.composite.composite_controller import (
        CompositeController, HybridMobileBase)
    from robosuite.controllers.parts.arm.osc import OperationalSpaceController

    robots = getattr(env, 'robots', ())
    if len(robots) != 1:
        raise ValueError('RoboCasa controller origin requires one PandaOmron robot')
    composite = getattr(robots[0], 'composite_controller', None)
    if (type(composite) is not HybridMobileBase or list(composite.arms) != ['right'] or
            composite.sim is not env.sim or
            getattr(composite.update_state, '__self__', None) is not composite or
            getattr(composite.update_state, '__func__', None) is not CompositeController.update_state or
            getattr(composite.get_controller_base_pose, '__self__', None) is not composite or
            getattr(composite.get_controller_base_pose, '__func__', None) is not
            CompositeController.get_controller_base_pose):
        raise ValueError('RoboCasa controller origin implementation differs')
    arm = composite.part_controllers.get('right')
    if (type(arm) is not OperationalSpaceController or arm.sim is not env.sim or
            getattr(arm.update_origin, '__self__', None) is not arm or
            getattr(arm.update_origin, '__func__', None) is not OperationalSpaceController.update_origin):
        raise ValueError('RoboCasa arm origin implementation differs')

    def signature(value):
        array = np.asarray(value)
        return array.dtype.str, array.shape, array.tobytes()

    before_state = signature(env.sim.get_state().flatten())
    fields = ('act', 'ctrl', 'mocap_pos', 'mocap_quat', 'qfrc_applied',
              'xfrc_applied', 'userdata')
    before_controls = {key: signature(getattr(env.sim.data, key)) for key in fields}
    old_pos, old_ori = np.array(arm.origin_pos, copy=True), np.array(arm.origin_ori, copy=True)
    expected_pos, expected_ori = composite.get_controller_base_pose('right')
    if (np.shape(expected_pos) != (3,) or np.shape(expected_ori) != (3, 3) or
            not np.isfinite(expected_pos).all() or not np.isfinite(expected_ori).all()):
        raise ValueError('RoboCasa current controller base pose is invalid')
    composite.update_state()
    if (signature(env.sim.get_state().flatten()) != before_state or
            any(signature(getattr(env.sim.data, key)) != value
                for key, value in before_controls.items())):
        raise ValueError('RoboCasa controller origin refresh changed physical state or controls')
    if (signature(arm.origin_pos) != signature(expected_pos) or
            signature(arm.origin_ori) != signature(expected_ori)):
        raise ValueError('RoboCasa controller origin differs from current native base pose')
    return dict(method='CompositeController.update_state -> OperationalSpaceController.update_origin',
                calls=1, phase='after official source reset_to and forward; before first command',
                before={'position': old_pos.tolist(), 'orientation': old_ori.tolist()},
                after={'position': np.asarray(arm.origin_pos).tolist(),
                       'orientation': np.asarray(arm.origin_ori).tolist()},
                state_controls_bitwise_unchanged=True, extra_physics_steps=0,
                goals_grippers_and_nullspace_reset=False)


def step_current_frame(env, command):
    """Submit once, then refresh observations and predicates at the final state.

    Native Kitchen.step already calls every fixture's update_state. Calling that
    again can move joints or change latched appliance state. Only the selected
    Drawer interior needed by CounterToDrawer is refreshed here; its pinned
    implementation updates Python region metadata, not physics or controls.
    """
    env.step(command)
    state = np.asarray(env.sim.get_state().flatten()).copy()
    fields = ('act', 'ctrl', 'mocap_pos', 'mocap_quat', 'qfrc_applied',
              'xfrc_applied', 'userdata')
    controls = {key: np.array(getattr(env.sim.data, key), copy=True)
                for key in fields if hasattr(env.sim.data, key)}

    def unchanged():
        if (not np.array_equal(state, env.sim.get_state().flatten()) or
                any(not np.array_equal(value, getattr(env.sim.data, key))
                    for key, value in controls.items())):
            raise ValueError('RoboCasa current-frame refresh changed physical state or controls')

    # Run after native _post_action / fixture updates, which may themselves edit
    # qpos. Forward refreshes derived poses, contacts and solver caches without
    # another integration step or controller command.
    env.sim.forward()
    unchanged()
    if type(env).__name__ == 'PickPlaceCounterToDrawer':
        from robocasa.models.fixtures.cabinets import Drawer
        drawer = env.drawer
        if (not isinstance(drawer, Drawer) or
                getattr(drawer.update_state, '__func__', None) is not Drawer.update_state):
            raise ValueError('RoboCasa selected drawer refresh implementation differs')
        drawer.update_state(env)
        unchanged()
    obs = env._get_observations(force_update=True)
    success = bool(env._check_success())
    reward = float(env.reward(command))
    done = bool(env.done)
    unchanged()
    return obs, reward, done, success


def execute_commands(env, raw, buffer):
    """A transient success must not discard the remaining original commands."""
    commands = native_actions(raw)
    initial_time, first_success, success = float(env.sim.data.time), None, False
    for step, (original, command) in enumerate(zip(raw, commands), 1):
        buffer.check()
        obs, reward, done, success = step_current_frame(env, command)
        if success and first_success is None:
            first_success = step
        elapsed = float(env.sim.data.time)-initial_time
        if abs(elapsed-step/20) > 1e-8:
            raise ValueError('Native RoboCasa clock differs from one 20 Hz call per source action')
        buffer.append({'command__source_lerobot_action':original.copy(),
                       'command__environment_action':command.copy()}, observation_frame(env,obs,native_done=done),
                      float(reward),bool(done),False,round(elapsed*1e9))
        if done and step < len(commands):
            raise CandidateStop('native_termination_before_source_exhausted')
    if not success:
        raise CandidateStop('all_source_actions_executed_without_final_native_success')
    return first_success
