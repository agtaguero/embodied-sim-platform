"""Offline child environment, preserving the allocated device scope."""
import os
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]

def process_environment(config):
    """Use the same explicit GPU for qualification, probing and execution."""
    environment = {**os.environ, "PYTHONPATH": str(ROOT), "HF_HUB_OFFLINE": "1",
                   "TRANSFORMERS_OFFLINE": "1", "XLA_PYTHON_CLIENT_PREALLOCATE": "false",
                   "PYTHONDONTWRITEBYTECODE": "1"}
    if "cuda_device" in config:
        raise ValueError("Select GPU devices in execution capacity, not in model bindings")
    return environment
