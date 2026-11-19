"""Lossless LeRobot feature mapping shared by publication and export."""
import numpy as np

from .dataset import ROBOTWIN_PLAN


def nominal_fps(profile, times):
    if profile.get("timing_mode") == "robotwin_official_capture":
        fps = profile.get("nominal_frequency_hz")
        if type(fps) is not int or fps < 1:
            raise ValueError("Invalid official RoboTwin collection frequency")
        return fps
    return max(1, round(1e9 / float(np.median(np.diff(times)))))


def feature_mapping(arrays):
    features, mapping = {}, {}
    commands = [key for key in arrays if key.startswith("command__")]
    for key, values in arrays.items():
        if key == ROBOTWIN_PLAN:
            continue  # The original path file travels with the bundled native episode.
        shape = tuple(values.shape[1:]) or (1,)
        image = key.startswith("obs__") and values.dtype == np.uint8 and len(shape) == 3 and shape[-1] == 3
        if key.startswith("obs__"):
            name = "observation." + ("images." if image else "") + key[5:]
        elif key.startswith("command__"):
            name = "action" if len(commands) == 1 else "action." + key[9:]
        elif key.startswith("state__"):
            name = "privileged_state." + key[7:]
        else:
            name = "native." + key
        if name in features or "next." + name in features:
            raise ValueError("原始字段映射到重复的 LeRobot 名称")
        # LeRobot statistics subtract quantiles; boolean features use a lossless
        # uint8 view, with their original dtype retained in the mapping/native NPZ.
        dtype = "image" if image else "uint8" if values.dtype.kind == "b" else str(values.dtype)
        features[name] = {"dtype": dtype, "shape": shape,
                          "names": ["height", "width", "channels"] if image else None}
        mapping[name] = {"key": key, "offset": 0, "source_dtype": str(values.dtype)}
        if key.startswith(("obs__", "state__")) or key == "sim_time_ns":
            next_name = "next." + name
            features[next_name] = dict(features[name])
            mapping[next_name] = {"key": key, "offset": 1, "source_dtype": str(values.dtype)}
    return features, mapping
