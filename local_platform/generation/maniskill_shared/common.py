"""Shared ManiSkill observation, recording and runtime-path contracts."""
from __future__ import annotations

from pathlib import Path
import numpy as np

from ..native import CandidateStop, array, numeric_tree, scalar


def native_state_arrays(state):
    """Keep large drawing scenes below the dataset's named-array limit.

    Drawing environments have hundreds of homogeneous ink actors. Pack all
    actor states into one matrix, preserving the lexicographic name order in
    the episode profile rather than dropping state or relaxing the contract.
    """
    actors = state.get("actors", {})
    if len(actors) <= 128:
        return numeric_tree(state, unbatch=True)
    packed = []
    for name in sorted(actors):
        value = array(actors[name])
        if value.shape != (1, 13):
            raise ValueError("Packed native actor state must have one 13-value world state")
        packed.append(value[0])
    fields = numeric_tree({key: value for key, value in state.items() if key != "actors"}, unbatch=True)
    fields["actors_packed"] = np.stack(packed)
    return fields

def observation_frame(env, obs):
    """Policy observations are RGB/proprioception; native hidden state is separate."""
    native = env.unwrapped
    frame = {}
    for camera, values in sorted(obs.get("sensor_data", {}).items()):
        if "rgb" not in values:
            continue
        image = array(values["rgb"])
        if image.ndim == 4 and image.shape[0] == 1:
            image = image[0]
        if image.dtype != np.uint8 or image.ndim != 3 or image.shape[-1] != 3:
            raise ValueError("ManiSkill RGB must be uint8 HWC")
        frame[f"obs__rgb_{camera}"] = image
    if not any(key.startswith("obs__rgb_") for key in frame):
        raise ValueError("native generation requires at least one RGB camera")
    frame.update({"obs__" + key: value for key, value in
                  numeric_tree(native.agent.get_proprioception(), unbatch=True).items()})
    frame.update({"state__" + key: value for key, value in
                  native_state_arrays(native.get_state_dict()).items()})
    return frame

class RecordingEnv:
    """A minimal Gym proxy passed to the official solver (not its unwrapped env)."""
    def __init__(self, env, buffer, seed, capture=observation_frame):
        self.env, self.buffer, self.seed, self.capture = env, buffer, seed, capture
        self.last_info = {}
        self.success = False

    def __getattr__(self, name):
        return getattr(self.env, name)

    @property
    def unwrapped(self):
        return self.env.unwrapped

    def reset(self, *, seed=None, **kwargs):
        if seed != self.seed:
            raise ValueError("solver changed the frozen candidate seed")
        if self.buffer.frames:
            raise ValueError("solver attempted a second reset in one candidate")
        self.buffer.check()
        obs, info = self.env.reset(seed=seed, **kwargs)
        if bool(scalar(info.get("success", False))):
            raise CandidateStop("initial_state_success")
        self.buffer.reset(self.capture(self.env, obs))
        self.last_info = info
        return obs, info

    def step(self, action):
        self.buffer.check()
        command = array(array(action).astype(np.float32))
        shape = tuple(self.env.unwrapped.single_action_space.shape)
        if command.shape != shape:
            raise ValueError(f"expert command shape {command.shape} differs from {shape}")
        space = self.env.unwrapped.single_action_space
        if np.any(command < np.asarray(space.low) - 1e-5) or np.any(command > np.asarray(space.high) + 1e-5):
            raise CandidateStop("command_out_of_bounds")
        obs, reward, terminated, truncated, info = self.env.step(command)
        self.last_info = info
        self.success = bool(scalar(info.get("success", False)))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        timestep = float(self.unwrapped.control_timestep)
        self.buffer.append({"command__environment_action": command}, self.capture(self.env, obs),
                           float(scalar(reward)), terminated or self.success,
                           truncated and not self.success,
                           round((self.buffer.steps + 1) * timestep * 1_000_000_000))
        if self.success:
            raise CandidateStop("native_success", success=True)
        if terminated or truncated:
            raise CandidateStop("native_terminated" if terminated else "native_horizon")
        if self.buffer.steps >= self.buffer.max_steps:
            raise CandidateStop("step_budget")
        return obs, reward, terminated, truncated, info

def _runtime_paths(execution):
    project = execution.get("project_root")
    if project is None:
        python = Path(execution["python"]).absolute()
        project = next((parent.parent for parent in python.parents if parent.name == ".runtimes"),
                       Path(__file__).resolve().parents[3])
    project = Path(project)
    return (Path(execution.get("asset_root", project / ".runtimes/assets/maniskill")),
            Path(execution.get("cache_root", project / ".cache")))
