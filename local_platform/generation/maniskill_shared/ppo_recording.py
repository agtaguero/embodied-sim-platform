"""Shape-checked PPO observations and unmodified raw actor commands."""
import numpy as np
from ..native import array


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
