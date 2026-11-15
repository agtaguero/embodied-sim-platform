"""Shared replay failure, state and command recording contracts.

PushT goal/reward-history and RollBall initial-state semantics remain in their
task adapters. Raw commands are recorded before the native controller acts.
"""
import numpy as np
from ..native import CandidateStop, array, scalar, generation_loop

class StructuralReplayError(RuntimeError):
    """A recorded execution error stops this provider's entire native batch."""

def fail_fast_loop(spec, output_dir, emit, candidate, *, torch=None, label="ManiSkill", loop=generation_loop):
    def checked_emit(kind, **fields):
        emit(kind, **fields)
        # generation_loop emits after its exception handler. Raising here keeps
        # the real rejected ledger entry and fails the worker before candidate2.
        if kind == 'candidate' and fields.get('reason') == 'native_execution_error':
            raise StructuralReplayError(f'{label} replay stopped after native_execution_error: '
                                        + fields.get('detail', ''))
    return loop(spec, output_dir, checked_emit, candidate, torch=torch)

def native_controller_types():
    from mani_skill.agents.controllers.pd_joint_pos import (
        PDJointPosController, PDJointPosControllerConfig,
        PDJointPosMimicController, PDJointPosMimicControllerConfig,
    )
    return (PDJointPosController, PDJointPosControllerConfig,
            PDJointPosMimicController, PDJointPosMimicControllerConfig)

def checked_state(state, layout, label="ManiSkill"):
    if set(state) != {'actors', 'articulations'}:
        raise ValueError(f'{label} replay native full state categories differ')
    leaves = {category + '/' + key: array(value)
              for category, values in state.items() for key, value in values.items()}
    if set(leaves) != set(layout):
        raise ValueError(f'{label} replay native full state fields differ')
    if any(value.shape != (1, layout[key]) or value.dtype != np.float32 for key, value in leaves.items()):
        raise ValueError(f'{label} replay native full state requires singleton float32 batch')
    return leaves

def run_episode(env, actions, initial, episode, buffer, *, capture, layout, horizon, action_dimension, mode, label):
    native = env.unwrapped
    source_state = checked_state(initial, layout)
    env.reset(seed=episode['seed'])
    checked_state(native.get_state_dict(), layout)
    # Restore the recorded randomized goal along with cube, table and Panda.
    # Native reset may generate a different goal; never recompute or snap it.
    native.set_state_dict(initial)  # The only state restoration in this candidate.
    restored = checked_state(native.get_state_dict(), layout)
    max_error = max(float(np.max(np.abs(restored[key] - source_state[key]))) for key in layout)
    if max_error > 1e-6:
        raise ValueError(f'{label} native initial state differs after restoration: ' + str(max_error))
    obs = native.get_obs()
    if bool(scalar(native.evaluate()['success'])):
        raise CandidateStop('initial_state_success')
    buffer.reset(capture(env, obs))
    out_of_range, rotation_projected = 0, 0
    for raw in actions:
        buffer.check()
        if buffer.steps >= horizon:
            raise CandidateStop('native_horizon')
        command = array(raw)
        if command.dtype != np.float32 or command.shape != (action_dimension,):
            raise ValueError(f'{label} replay command requires exact float32 {action_dimension}D source values')
        recorded = command.copy()
        # Metric only. Native controllers alone clip/scale seven joint deltas and the absolute gripper.
        if mode == 'pd_ee_delta_pose':
            radial = bool(np.linalg.norm(command[3:6]) > 1)
            rotation_projected += int(radial)
            out_of_range += int(np.any(np.abs(command[[0, 1, 2, 6]]) > 1) or radial)
        else:
            out_of_range += int(np.any(np.abs(command) > 1))
        obs, reward, terminated, truncated, info = env.step(command)
        success = bool(scalar(info['success']))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        buffer.append({'command__environment_action': recorded}, capture(env, obs), float(scalar(reward)),
                      terminated or success, truncated and not success,
                      round((buffer.steps + 1) * float(native.control_timestep) * 1e9))
        if success:
            return buffer.finish(), {**({'rotation_radial_projection_transitions': rotation_projected}
                                        if mode == 'pd_ee_delta_pose' else {}),
                                     'out_of_range_transitions': out_of_range,
                                     'initial_state_max_abs_error': max_error}
        if terminated or truncated:
            raise CandidateStop('native_terminated' if terminated else 'native_horizon')
    raise CandidateStop('source_actions_exhausted_without_native_success')
