"""Reviewed LiftPegUpright-v1 pd_joint_delta_pos replay adapter."""
from ..maniskill_shared import replay_runtime, replay_validation
from ..maniskill_shared.replay_runtime import StructuralReplayError as StructuralReplayError
from ..maniskill_shared.replay_validation import ARM as ARM, FINGERS as FINGERS
from ..maniskill_shared.common import observation_frame
from ..native import generation_loop
from .assets import verify_assets
from .source import PROFILE, HORIZON, MODE, definition, load_episode, verify_source

NATIVE_SUCCESS = PROFILE['runtime']['profile']['native_success_definition']
TASK_STATE_POLICY = PROFILE['runtime']['profile']['task_state_policy']


def native_controller_types():
    return replay_validation.native_controller_types(MODE)


def validate_native(native, assets):
    return replay_validation.validate_native(native, assets, PROFILE, native_controller_types())


def fail_fast_loop(spec, output_dir, emit, candidate, *, torch=None):
    return replay_runtime.fail_fast_loop(spec, output_dir, emit, candidate, torch=torch,
        label=PROFILE['runtime']['label'], loop=generation_loop)


def checked_state(state, layout):
    return replay_runtime.checked_state(state, layout, PROFILE['runtime']['label'])


def run_episode(env, actions, initial, episode, buffer, *, capture=observation_frame):
    return replay_runtime.run_episode(env, actions, initial, episode, buffer, capture=capture,
        layout=definition()['state_layout'], horizon=HORIZON, action_dimension=PROFILE['action_dimension'],
        mode=MODE, label=PROFILE['runtime']['label'])


def profile(native, assets=None):
    return replay_runtime.profile(native, assets, PROFILE, definition()['state_layout'])


def generate(spec, output_dir, emit):
    return replay_runtime.generate(spec, output_dir, emit, binding=PROFILE, verify_source=verify_source,
        verify_assets=verify_assets, load_episode=load_episode, validate_native=validate_native,
        run_episode=run_episode, profile=profile, loop=fail_fast_loop)
