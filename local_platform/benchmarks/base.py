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


def pose_matrix(position, quaternion):
    """Construct a measured world-from-base transform from an xyzw pose."""
    import numpy as np
    from local_platform.integration.processors import quaternion_to_matrix
    result = np.eye(4, dtype=np.float64)
    result[:3, :3] = quaternion_to_matrix(quaternion)
    result[:3, 3] = vector(position)
    return result


def sapien_pose_matrix(pose):
    return pose_matrix(*pose_xyzw(pose))


def mujoco_body_matrix(sim, body_name):
    """Read the current body transform, including mobile-base motion."""
    import numpy as np
    result = np.eye(4, dtype=np.float64)
    result[:3, 3] = sim.data.get_body_xpos(body_name)
    result[:3, :3] = sim.data.get_body_xmat(body_name).reshape(3, 3)
    return result


def observation_envelope(*, images, position, quaternion, frame, reference_point,
                         gripper_open, world_from_robot_base, instruction, provenance,
                         gripper_joints=None, gripper_joint_names=None):
    """Native state with explicit frames; checkpoint tensor layouts live elsewhere."""
    import numpy as np
    from local_platform.integration.processors import unit_quaternion
    transform = np.asarray(world_from_robot_base, dtype=np.float64)
    if (transform.shape != (4, 4) or not np.isfinite(transform).all()
            or not np.allclose(transform[3], [0, 0, 0, 1])
            or not np.allclose(transform[:3, :3].T @ transform[:3, :3], np.eye(3), atol=1e-5)
            or not np.isclose(np.linalg.det(transform[:3, :3]), 1, atol=1e-5)):
        raise ValueError("Native robot base transform must be a measured rigid pose")
    position = vector(position)
    if position.shape != (3,) or not np.isfinite(position).all():
        raise ValueError("Native end-effector position must be finite xyz")
    if frame not in {"world", "robot_base"} or not isinstance(reference_point, str) or not reference_point:
        raise ValueError("Native pose requires an explicit frame and reference point")
    opening = float(gripper_open)
    if not np.isfinite(opening) or not 0 <= opening <= 1:
        raise ValueError("Measured gripper opening must be in [0,1]")
    quaternion = vector(quaternion)
    unit_quaternion(quaternion)  # Validate without perturbing native float32 observations.
    state = {"arm": {"kind": "ee_pose", "values": np.r_[position, quaternion].astype(np.float32),
                     "frame": frame, "reference_point": reference_point, "units": "m,xyzw"},
             "gripper": {"kind": "gripper_opening", "values": np.asarray([opening], np.float32), "units": "fraction"}}
    if gripper_joints is not None:
        joints = vector(gripper_joints)
        if not np.isfinite(joints).all() or len(joints) != len(gripper_joint_names or []):
            raise ValueError("Measured gripper joints require matching native joint names")
        state["gripper_joints"] = {"kind": "joint_position", "values": joints.astype(np.float32),
                                    "units": "m", "joint_names": list(gripper_joint_names)}
    result = {"schema_version": "robot-observation.v1", "images": {}, "state": state,
              "frames": {"world_from_robot_base": transform.tolist()}, "instruction": instruction,
              "provenance": dict(provenance)}
    for name, descriptor in images.items():
        if descriptor.get("role") not in {"front", "wrist"} or descriptor.get("orientation") not in {"upright", "libero_raw"}:
            raise ValueError("Native camera must declare role and orientation")
        result["images"][name] = dict(descriptor, data=rgb(descriptor["data"]))
    if not any(value["role"] == "front" for value in result["images"].values()):
        raise ValueError("A native front camera is required")
    return result


def semantic_command(action, *, frame, reference_point):
    """Validate the supported native groups without reading model/source metadata."""
    import numpy as np
    if not isinstance(action, dict) or action.get("schema_version") != "robot-action.v1":
        raise ValueError("Native adapters require a robot-action.v1 envelope")
    groups = action.get("groups")
    if not isinstance(groups, list) or len(groups) != 2 or any(not isinstance(g, dict) for g in groups):
        raise ValueError("Native adapters require exactly arm and gripper groups")
    named = {group.get("name"): group for group in groups}
    if set(named) != {"arm", "gripper"}:
        raise ValueError("Native action contains duplicate or unmapped actuator groups")
    arm, grip = named["arm"], named["gripper"]
    if (arm.get("kind") != "ee_delta_pose" or arm.get("units") != "m,rad"
            or arm.get("frame") != frame or arm.get("reference") != "measured"
            or arm.get("reference_point") != reference_point):
        raise ValueError("Native arm command differs from its measured pose frame/reference point")
    if (grip.get("kind") != "gripper_direction" or grip.get("units") != "direction"
            or grip.get("positive") != "close"):
        raise ValueError("Native gripper command must declare positive-close direction semantics")
    if np.asarray(arm.get("values")).dtype.kind not in "fiu" or np.asarray(grip.get("values")).dtype.kind not in "fiu":
        raise ValueError("Native physical action values must be real numbers")
    values, direction = np.asarray(arm.get("values"), dtype=np.float64), np.asarray(grip.get("values"), dtype=np.float64)
    period = action.get("sample_period_s")
    if (values.shape != (6,) or not np.isfinite(values).all() or direction.shape != (1,)
            or not np.isfinite(direction).all() or direction[0] not in (-1, 0, 1)
            or isinstance(period, bool) or not isinstance(period, (float, int))
            or not math.isfinite(period) or period <= 0):
        raise ValueError("Native semantic action has invalid units, values or sample period")
    return {"delta_position": values[:3], "delta_rotation": values[3:],
            "gripper_direction": float(direction[0]), "sample_period_s": float(period)}


def gripper_target(direction, current, lower, upper):
    """Positive closes, negative opens, zero holds the measured native position."""
    import numpy as np
    if direction not in (-1, 0, 1):
        raise ValueError("Gripper direction must be -1, 0, or 1")
    return np.asarray(lower if direction > 0 else upper if direction < 0 else current, dtype=np.float32)


def execution_info(command, *, clipped=False, conversion=None, **native_info):
    return dict(native_info, action_accepted=True, action_rejected=False, clipped=bool(clipped),
                acceptance_scope="native_command_submission", source_sample_period_s=command["sample_period_s"],
                conversion=conversion or {})


def inverse_linear(value, low, high):
    """Invert native [-1,1] → physical-range normalization, with saturation."""
    import numpy as np
    value, low, high = np.asarray(value), np.asarray(low), np.asarray(high)
    if np.any(high <= low) or not np.isfinite(value).all():
        raise ValueError("Invalid controller range or non-finite command")
    return np.clip(2 * (value - low) / (high - low) - 1, -1, 1).astype(np.float32)


def osc_input_from_physical(controller, physical):
    """Invert a native OSC affine law with one final float32 conversion.

    The centered formula preserves tiny signed deltas; adding one to a float32
    normalized delta before rescaling would erase them through cancellation.
    """
    import numpy as np
    physical = np.asarray(physical, dtype=np.float64)
    input_low, input_high = np.asarray(controller.input_min, dtype=np.float64), np.asarray(controller.input_max, dtype=np.float64)
    output_low, output_high = np.asarray(controller.output_min, dtype=np.float64), np.asarray(controller.output_max, dtype=np.float64)
    if np.any(input_high <= input_low) or np.any(output_high <= output_low) or not np.isfinite(physical).all():
        raise ValueError("Native OSC controller has an invalid affine scale")
    physical = np.clip(physical, output_low, output_high)
    result = (physical - (output_high + output_low) / 2) * ((input_high - input_low) / (output_high - output_low))
    result += (input_high + input_low) / 2
    return np.clip(result, input_low, input_high).astype(np.float32)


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


def maniskill_arm_command(controller, command, diagnostics=None):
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
    requested_rotation = rotation.copy()
    requested_position = position.copy()
    clipped = False
    if getattr(config, "normalize_action", False):
        clipped = bool(np.any(position < config.pos_lower) or np.any(position > config.pos_upper))
        position = inverse_linear(position, config.pos_lower, config.pos_upper)
        scale = float(config.rot_lower)
        if not math.isfinite(scale) or scale == 0:
            raise ValueError("Invalid native rotational controller scale")
        rotation = rotation / scale
        norm = np.linalg.norm(rotation)
        if norm > 1:
            rotation /= norm
            clipped = True
    if diagnostics is not None:
        diagnostics.update(clipped=clipped, requested_delta_position=requested_position.tolist(),
            requested_delta_euler_xyz=requested_rotation.tolist(),
            applied_delta_euler_xyz=(rotation * scale if config.normalize_action else rotation).tolist())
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

    def step(self, action):
        raise NotImplementedError

    def state(self):
        import numpy as np
        obs = self.observation()
        return np.asarray([*obs["state"]["arm"]["values"], *obs["state"]["gripper"]["values"]], dtype=np.float32)

    def frame(self):
        return next(item["data"] for item in self.observation()["images"].values() if item["role"] == "front")

    def close(self):
        if self.env is not None:
            self.env.close()
            self.env = None
