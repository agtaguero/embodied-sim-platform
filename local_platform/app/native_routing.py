"""Connect controller admission to the same benchmark rules used in the workers."""
from local_platform.libero_execution.native import validate_checkpoint_tasks as validate_libero_tasks
from local_platform.maniskill_execution import cluster as maniskill
from local_platform.models.serial_catalog import serial_model_options
from local_platform.simpler_execution.contract import MATCHING, PROTOCOL_ID

__all__ = ["validate_libero_tasks", "maniskill", "serial_model_options", "validate_simpler_plan"]


def validate_simpler_plan(protocol, model_id):
    if protocol == PROTOCOL_ID and model_id:
        raise ValueError("Simpler Bridge plans use their frozen checkpoints")
    if protocol == MATCHING and not model_id:
        raise ValueError("Select a registered model for Simpler Visual Matching")
