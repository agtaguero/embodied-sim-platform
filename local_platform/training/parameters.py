"""Dependency-free worker validation, also used before API acceptance."""
import math
import re

DEFAULTS = {"action_key": "action", "steps": 20, "batch_size": 32, "hidden_dim": 32,
            "learning_rate": 0.001, "seed": 7}


def parameters(value):
    required = {"dataset_id", "export_id", "observation_keys"}
    if not isinstance(value, dict) or set(value) - required - DEFAULTS.keys() or not required <= value.keys():
        raise ValueError("Invalid training parameter fields")
    spec = {**DEFAULTS, **value}
    if (not isinstance(spec["dataset_id"], str) or len(spec["dataset_id"]) > 128
            or not re.fullmatch(r"dataset-[a-zA-Z0-9_-]+", spec["dataset_id"])
            or not isinstance(spec["export_id"], str) or not re.fullmatch(r"export-[0-9a-f]{32}", spec["export_id"])):
        raise ValueError("Invalid training dataset/export identity")
    keys = spec["observation_keys"]
    if (not isinstance(keys, list) or not 1 <= len(keys) <= 32
            or any(not isinstance(key, str) or len(key) > 128 or not key.startswith("observation.")
                   or key.startswith("observation.images.") for key in keys) or len(set(keys)) != len(keys)):
        raise ValueError("Training needs distinct numeric observation fields")
    action = spec["action_key"]
    if not isinstance(action, str) or len(action) > 128 or action != "action" and not action.startswith("action."):
        raise ValueError("Training action must be an exported action field")
    for key, low, high in (("steps", 1, 1000), ("batch_size", 1, 256), ("hidden_dim", 4, 256), ("seed", 0, 2**32-1)):
        if type(spec[key]) is not int or not low <= spec[key] <= high:
            raise ValueError("Invalid bounded training parameter: " + key)
    rate = spec["learning_rate"]
    if type(rate) not in (float, int) or not math.isfinite(rate) or not 0 < rate <= .1:
        raise ValueError("Invalid finite learning rate")
    return spec
