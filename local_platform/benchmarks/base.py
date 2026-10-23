"""Small, model-independent native observation and action bridge helpers."""
from __future__ import annotations

from dataclasses import dataclass
import math


def array(value):
    import numpy as np
    if hasattr(value, "detach"):
        value = value.detach().cpu().numpy()
    return np.asarray(value)


def vector(value):
    return array(value).reshape(-1)


def scalar(value):
    value = vector(value)
    if value.size != 1:
        raise ValueError("Model evaluation requires one native environment")
    return value[0].item()


def rgb(value):
    import numpy as np
    value = array(value)
    if value.ndim == 4 and value.shape[0] == 1:
        value = value[0]
    if value.ndim != 3 or value.shape[2] not in (3, 4):
        raise ValueError("Native camera must provide an HWC RGB image")
    value = value[:, :, :3]
    if value.dtype != np.uint8:
        if not np.isfinite(value).all() or value.min() < 0 or value.max() > 1:
            raise ValueError("Floating native RGB values must be in [0,1]")
        value = np.rint(value * 255).astype(np.uint8)
    return np.ascontiguousarray(value)


def pose_xyzw(pose):
    """SAPIEN poses expose scalar-first quaternions, possibly batched."""
    import numpy as np
    p, q = vector(pose.p), vector(pose.q)
    if p.shape != (3,) or q.shape != (4,):
        raise ValueError("Expected one native SAPIEN pose")
    return p.astype(np.float32), q[[1, 2, 3, 0]].astype(np.float32)


def inverse_linear(value, low, high):
    """Invert native [-1,1] → physical-range normalization, with saturation."""
    import numpy as np
    value, low, high = np.asarray(value), np.asarray(low), np.asarray(high)
    if np.any(high <= low) or not np.isfinite(value).all():
        raise ValueError("Invalid controller range or non-finite command")
    return np.clip(2 * (value - low) / (high - low) - 1, -1, 1).astype(np.float32)


def controller_bounds(controller):
    # ManiSkill 3 stores physical bounds before replacing its public action
    # space with [-1,1]; ManiSkill2 keeps the original Box in _action_space.
    if hasattr(controller, "action_space_low"):
        return vector(controller.action_space_low), vector(controller.action_space_high)
    space = getattr(controller, "_action_space", controller.action_space)
    return vector(space.low), vector(space.high)


def hold_controller(controller):
    """A hold is zero delta/velocity, or the actual current absolute position."""
    import numpy as np
    config = controller.config
    low, high = controller_bounds(controller)
    if getattr(config, "use_delta", False) or "Vel" in type(controller).__name__:
        value = np.zeros_like(low)
    else:
        value = vector(controller.qpos)[:len(low)]
    if getattr(config, "normalize_action", False):
        return inverse_linear(value, low, high)
    return np.clip(value, low, high).astype(np.float32)


def maniskill_arm_command(controller, command):
    """Invert the pinned ManiSkill 3 EE controller, including its Euler law.

    3.0.1 PDEEPoseController uses XYZ Euler increments and, unusually, scales
    normalized rotation by config.rot_lower. Read that value, not its abs().
    """
    import numpy as np
    from local_platform.integration.processors import quaternion_to_matrix, rotvec_to_quaternion
    config = controller.config
    if not config.use_delta or config.frame != "root_translation:root_aligned_body_rotation":
        raise ValueError("Unsupported ManiSkill end-effector controller semantics")
    position = np.asarray(command["delta_position"], dtype=np.float32)
    matrix = quaternion_to_matrix(rotvec_to_quaternion(command["delta_rotation"]))
    # Intrinsic XYZ, matching native euler_angles_to_matrix(..., "XYZ").
    # Source increments are bounded below the Euler singularity.
    rotation = np.array([math.atan2(-matrix[1, 2], matrix[2, 2]),
                         math.asin(float(np.clip(matrix[0, 2], -1, 1))),
                         math.atan2(-matrix[0, 1], matrix[0, 0])])
    if getattr(config, "normalize_action", False):
        position = inverse_linear(position, config.pos_lower, config.pos_upper)
        scale = float(config.rot_lower)
        if not math.isfinite(scale) or scale == 0:
            raise ValueError("Invalid native rotational controller scale")
        rotation = rotation / scale
        norm = np.linalg.norm(rotation)
        if norm > 1:
            rotation /= norm
    return np.asarray([*position, *rotation], dtype=np.float32)


def simple_arm_command(controller, command):
    """Simpler controllers use physical axis-angle deltas in base-aligned axes."""
    import numpy as np
    config = controller.config
    if not config.use_delta or config.frame not in {"ee_align", "ee_align2"}:
        raise ValueError("Unsupported Simpler end-effector controller semantics")
    if getattr(config, "normalize_action", False):
        raise ValueError("Expected native Simpler physical-action controller")
    if not getattr(config, "use_target", False):
        return np.asarray([*command["delta_position"], *command["delta_rotation"]], dtype=np.float32)
    from local_platform.integration.processors import compose_delta_pose, quaternion_to_matrix, unit_quaternion
    # WidowX increments its previous controller target. Convert an increment
    # from the measured EE pose into that target accumulator's coordinates.
    current_pose = controller.compute_fk(controller.qpos) if config.frame == "ee_align2" else controller.ee_pose_at_base
    previous_pose = (controller.compute_fk(controller._last_drive_qpos_targets)
        if getattr(config, "delta_target_from_last_drive_target", False) else controller._target_pose)
    position, quaternion = pose_xyzw(current_pose)
    previous_position, previous_quaternion = pose_xyzw(previous_pose)
    desired_position, desired_quaternion = compose_delta_pose(position, quaternion,
        command["delta_position"], command["delta_rotation"], frame="root")
    left, right = desired_quaternion, np.r_[-previous_quaternion[:3], previous_quaternion[3]]
    relative = unit_quaternion(np.r_[left[3] * right[:3] + right[3] * left[:3] + np.cross(left[:3], right[:3]),
                                   left[3] * right[3] - np.dot(left[:3], right[:3])])
    if relative[3] < 0:
        relative = -relative
    sine = np.linalg.norm(relative[:3])
    rotation = relative[:3] * (2. if sine < 1e-8 else 2 * math.atan2(sine, relative[3]) / sine)
    if config.frame == "ee_align2":
        translation = desired_position - position - quaternion_to_matrix(relative) @ (previous_position - position)
    else:
        translation = desired_position - previous_position
    return np.asarray([*translation, *rotation], dtype=np.float32)


@dataclass
class NativeStep:
    reward: float
    success: bool
    terminated: bool
    truncated: bool
    command: object
    simulation_time: float
    physics_steps: int | None = None
    info: dict | None = None


class NativeAdapter:
    """Every native adapter owns reset, observations, control and success only."""
    stop_on_success = True

    def __init__(self, spec, plan, protocol, output_dir):
        self.spec, self.plan, self.protocol = spec, plan, protocol
        self.output_dir = output_dir
        self.env = None
        self.details, self.versions, self.episode_metadata = {}, {}, {}
        self.steps = 0

    def reset(self, seed, episode):
        raise NotImplementedError

    def observation(self):
        raise NotImplementedError

    def step(self, command, source_action):
        raise NotImplementedError

    def state(self):
        import numpy as np
        obs = self.observation()
        return np.asarray([*obs["ee_position"], *obs["ee_quaternion"], obs["gripper_open"]], dtype=np.float32)

    def frame(self):
        return self.observation()["images"]["front"]

    def close(self):
        if self.env is not None:
            self.env.close()
            self.env = None
