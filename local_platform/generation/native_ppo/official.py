"""Strict loading of the original official PickCube joint-policy checkpoint."""
from ..maniskill_shared.ppo_policy import load_agent_class, load_checkpoint
from .assets import PARAMETERS


def load_policy(assets, torch):
    binding = dict(assets, control_mode='pd_joint_delta_pos')
    return load_checkpoint(binding, torch, PARAMETERS['modes'], PARAMETERS['state_dimension'],
        PARAMETERS['label'], load_agent_class)
