"""Native frame sampling and frozen model-asset relocation for LIBERO replay."""
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
from ..native import array


def step_current_frame(env, command):
    """Execute once, then sample the resulting physical state consistently.

    Pinned robosuite finishes mj_step with derived poses/contact caches from
    before its final integration. Its returned observations, reward and LIBERO
    done (which is overwritten with success) can therefore refer to an older
    state. Forward does not integrate or issue another controller command, but
    it does refresh solver caches. Forced sampling advances observable clocks;
    both effects are part of the new execution identity and can affect later
    frames, so trajectories must be validated again under this implementation.
    """
    env.step(command)
    current_time = float(env.sim.data.time)
    env.sim.forward()
    env._post_process()
    obs = env.env._get_observations(force_update=True)
    success = bool(env.check_success())
    reward = float(env.env.reward(command))
    # The wrapper's returned done is stale task success, not the horizon flag.
    truncated = bool(env.env.done) and not success
    if float(env.sim.data.time) != current_time:
        raise ValueError("LIBERO observation refresh advanced simulation time")
    return obs, reward, success, truncated

def observation_frame(env, obs):
    frame = {}
    for camera in ("agentview", "robot0_eye_in_hand"):
        image = array(obs[camera + "_image"])
        if image.dtype != np.uint8 or image.shape != (128, 128, 3):
            raise ValueError("LIBERO replay requires native uint8 128x128 RGB")
        frame["obs__rgb_" + camera] = np.ascontiguousarray(image[::-1])
    for field in ("joint_pos", "joint_vel", "eef_pos", "eef_quat", "gripper_qpos", "gripper_qvel"):
        if "robot0_" + field in obs:
            frame["obs__" + field] = array(obs["robot0_" + field])
    frame["state__mujoco_flattened"] = array(env.get_sim_state())
    return frame

def check_model_files(xml, roots):
    """Only the pinned native asset trees may resolve source model file references."""
    tree = ET.fromstring(xml)
    roots = [Path(root).resolve() for root in roots]
    for node in tree.iter():
        for attribute in ("file", "meshdir", "texturedir", "assetdir"):
            value = node.get(attribute)
            if value and not any(Path(value).resolve().is_relative_to(root) for root in roots):
                raise ValueError("Source model references an asset outside the pinned runtime")
    return xml

def relocate_model_assets(xml, libero_assets, robosuite_assets):
    """Relocate only known upstream asset suffixes, retaining model physics."""
    tree = ET.fromstring(xml)
    for node in tree.iter():
        value = node.get("file")
        if not value:
            continue
        parts = Path(value).parts
        selected = None
        for index in range(len(parts) - 1):
            if parts[index:index + 2] in (("libero", "assets"), ("chiliocosm", "assets")):
                selected = (Path(libero_assets), parts[index + 2:])
            elif parts[index:index + 3] == ("robosuite", "models", "assets"):
                selected = (Path(robosuite_assets), parts[index + 3:])
        if selected:
            root, suffix = selected
            candidate = root.joinpath(*suffix).resolve()
            if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
                raise ValueError("Source model asset is missing or escapes the pinned tree")
            node.set("file", str(candidate))
    # All model file references above are absolute pinned assets. Legacy models
    # retain meshdir="meshes/", which is then unused; keep search directories
    # inside the same pinned tree rather than resolving against the worker cwd.
    compiler = tree.find("compiler")
    if compiler is not None:
        for attribute in ("meshdir", "texturedir", "assetdir"):
            if compiler.get(attribute):
                compiler.set(attribute, str(Path(libero_assets).resolve()))
    return check_model_files(ET.tostring(tree, encoding="unicode"), [libero_assets, robosuite_assets])
