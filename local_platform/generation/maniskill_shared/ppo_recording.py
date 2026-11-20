"""Shape-checked PPO observations and unmodified raw actor commands."""
import numpy as np

from ..native import array, scalar
from .common import RecordingEnv


def policy_state(obs, dimension, label):
    state = array(obs)
    if state.shape != (1, dimension) or state.dtype != np.float32:
        raise ValueError(f'{label} PPO requires native float32 state with shape (1, {dimension})')
    return state[0].copy()


def raw_command(action, mode, modes, label):
    if mode not in modes:
        raise ValueError(f'Unsupported {label} PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, modes[mode]['action_dimension']):
        raise ValueError(f'{label} PPO requires finite float32 actor_mean of the bound dimension')
    return command[0].copy()


class RawPolicyRecordingEnv(RecordingEnv):
    """Submit and record the exact actor output; native controllers preprocess it.

    Official PPO submits values outside the declared normalized Box. Rotation
    uses radial projection, so componentwise clipping changes direction. Even
    pre-projecting radially can be projected again after float32 roundoff. This
    recorder accepts raw finite float32 commands; native bounds and the
    shared RecordingEnv are unchanged.
    """
    dimension = None
    wrapped_action_space = False
    reject_success_and_failure = False
    label = 'PPO'

    def step(self, action):
        self.buffer.check()
        command = array(action)
        space = self.env.single_action_space if self.wrapped_action_space else self.unwrapped.single_action_space
        if (command.dtype != np.float32 or command.shape != tuple(space.shape)
                or self.dimension is not None and command.shape != (self.dimension,)):
            raise ValueError(f'{self.label} raw command shape/dtype differs from its controller')
        result = self.record_command(command)
        if self.reject_success_and_failure and self.success and bool(scalar(self.last_info.get('fail', False))):
            raise ValueError(f'{self.label} native success and failure cannot both be true')
        return result
