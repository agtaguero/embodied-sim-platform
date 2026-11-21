"""Reviewed PushT-v1 pd_ee_delta_pos replay adapter."""
from contextlib import ExitStack

from ..maniskill_shared.pusht_position_ik import bind_position_ik, load_compute_ik
from ..maniskill_shared import replay_runtime, replay_validation
from ..maniskill_shared.replay_runtime import StructuralReplayError as StructuralReplayError
from ..maniskill_shared.replay_validation import ARM as ARM, FINGERS as FINGERS
from ..maniskill_shared.common import observation_frame
from ..native import generation_loop
from .assets import verify_assets
from .source import PROFILE, HORIZON, MODE, definition, load_episode, verify_source
from ..maniskill_shared.replay_task_state import FixedTaskState

_task_state = FixedTaskState(PROFILE['runtime']['task_state'], PROFILE['runtime']['label'])
TASK_ARRAY_SHAPES = {name: tuple(shape) for name, shape in PROFILE['runtime']['task_state']['array_shapes'].items()}
TASK_CONSTANTS = PROFILE['runtime']['task_state']['constants']
task_snapshot = _task_state.task_snapshot
check_fixed_goals = _task_state.check_fixed_goals

NATIVE_SUCCESS = PROFILE['runtime']['profile']['native_success_definition']
TASK_STATE_POLICY = PROFILE['runtime']['profile']['task_extra_state_policy']


def native_controller_types():
    return replay_validation.native_controller_types(MODE)


def validate_native(native, assets):
    return replay_validation.validate_native(native, assets, PROFILE, native_controller_types())


def fail_fast_loop(spec, output_dir, emit, candidate, *, torch=None):
    return replay_runtime.fail_fast_loop(spec, output_dir, emit, candidate, torch=torch,
        label=PROFILE['runtime']['label'], loop=generation_loop)


def checked_state(state, layout):
    return replay_runtime.checked_state(state, layout, PROFILE['runtime']['label'])


def run_episode(env, actions, initial, episode, buffer, *, capture=observation_frame, state_checks=_task_state):
    return replay_runtime.run_episode(env, actions, initial, episode, buffer, capture=capture,
        layout=definition()['state_layout'], horizon=HORIZON, action_dimension=PROFILE['action_dimension'],
        mode=MODE, label=PROFILE['runtime']['label'], state_checks=state_checks)


def profile(native, assets=None):
    return replay_runtime.profile(native, assets, PROFILE, definition()['state_layout'])


def generate(spec, output_dir, emit):
    import torch

    controller = spec['execution'][PROFILE['runtime']['asset_key']]['position_controller']
    compute_ik = load_compute_ik(controller, torch)

    class BoundTaskState(FixedTaskState):
        def __init__(self, stack):
            super().__init__(_task_state.contract, _task_state.label)
            self.stack = stack

        def after_restore(self, native, before):
            metrics = super().after_restore(native, before)
            # reset reconfigures the robot. Bind the solver that will execute the source actions.
            self.stack.enter_context(bind_position_ik(native, controller, torch, compute_ik))
            return metrics

    def record_episode(env, actions, initial, episode, buffer):
        with ExitStack() as stack:
            return run_episode(env, actions, initial, episode, buffer, state_checks=BoundTaskState(stack))

    return replay_runtime.generate(spec, output_dir, emit, binding=PROFILE, verify_source=verify_source,
        verify_assets=verify_assets, load_episode=load_episode, validate_native=validate_native,
        run_episode=record_episode, profile=profile, loop=fail_fast_loop)
