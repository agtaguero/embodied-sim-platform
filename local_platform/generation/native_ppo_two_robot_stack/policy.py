"""Strict official checkpoint loading for TwoRobotStackCube."""
from ..native_ppo.official import load_agent_class
from ..maniskill_shared.ppo_policy import load_checkpoint
from ..maniskill_shared.profiles import ppo_profile
from .assets import MODES


def load_policy(assets, torch):
    profile = ppo_profile('native_ppo_two_robot_stack')
    return load_checkpoint(assets, torch, MODES, profile['state_dimension'], profile['label'], load_agent_class)
