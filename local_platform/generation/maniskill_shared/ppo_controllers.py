"""Resolve fixed native PPO controller symbols to actual class objects."""


def controller_class(name):
    from mani_skill.agents.controllers import (
        PDEEPosController,
        PDEEPoseController,
        PDJointPosController,
        PDJointPosMimicController,
    )
    return {
        'PDEEPosController': PDEEPosController,
        'PDEEPoseController': PDEEPoseController,
        'PDJointPosController': PDJointPosController,
        'PDJointPosMimicController': PDJointPosMimicController,
    }[name]
