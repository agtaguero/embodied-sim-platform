"""The three frozen LIBERO checkpoints' boundary to physical robot IO.

Simulator adapters never construct these checkpoint tensors or decode LIBERO
controller units. Native LIBERO observations remain byte-identical. Transfers
use an explicitly frozen *virtual* Panda frame; identifying another robot's
control point with the Panda observation point is an experimental assumption,
not a claim of camera or tool calibration.
"""
from __future__ import annotations

import copy


CHECKPOINT_PROFILE = "libero-panda-checkpoint.v1"
SOURCE_ACTION_PROFILE = "libero-panda-osc-command-v1"
SOURCE_REFERENCE_POINT = "gripper0_grip_site_position_robot0_right_hand_orientation"
SOURCE_GRIPPER_JOINTS = ["gripper0_finger_joint1", "gripper0_finger_joint2"]

# Read from the installed, pinned ControlEnv without renderer/model inference:
# libero_10 task 0, official initial state 0, seed 42, ten open-gripper steps.
# Values also follow OnTheGroundPanda.base_xpos_offset['living_room_table'] and
# the 0.70 m table width. This is one declared virtual reference, not a universal
# LIBERO world origin (other native tasks have different base placements).
SOURCE_REFERENCE = {
    "id": "libero10-task0-init0-reference.v1",
    "source_revision": "8f1084e3132a39270c3a13ebe37270a43ece2a01",
    "task_id": "LIVING_ROOM_SCENE2_put_both_the_alphabet_soup_and_the_tomato_sauce_in_the_basket",
    "init_state_index": 0,
    "seed": 42,
    "warmup_steps": 10,
    "measurement": "native ControlEnv, cameras/renderers disabled; no policy inference",
    "fixture_sha256": "542af1fa36eb26418d53960304fb1037ad777db83fa53b0b4b260c4fa214ac75",
    "world_from_robot_base": [[1., 0., 0., -.51], [0., 1., 0., 0.],
                              [0., 0., 1., .42], [0., 0., 0., 1.]],
    "quaternion_reference_xyzw": [0.9996368288993835, -0.0004548020369838923,
                                  -0.026943590492010117, -0.00012095760757802054],
    "position_site": "gripper0_grip_site",
    "orientation_body": "robot0_right_hand",
    "base_body": "robot0_base",
    "right_hand_from_grip_site": [[0., 1., 0., 0.], [-1., 0., 0., 0.],
                                  [0., 0., 1., .097], [0., 0., 0., 1.]],
    "source_files_sha256": {
        "libero/envs/robots/on_the_ground_panda.py":
            "7d580aeee632e164f327cf6b1951861bec40cf814cdbe92bcfc469a93e1f9fa8",
        "libero/envs/problems/libero_living_room_tabletop_manipulation.py":
            "a13bc0a92ff746d572a6d76e09add98dafad70d88928555068728641c6c9de10",
        "robosuite/models/assets/grippers/panda_gripper.xml":
            "d9d68123909d6910488310d0fae4e358ed4ac831c6d0957f3e30893a5412baac",
        "robosuite/robots/single_arm.py":
            "d233b1b785e8f88ffb5df1357666b02a397ae930ce98181b079e0496ab35fc57",
    },
}


def mapping_for_benchmark(benchmark, robot_id=None, controlled_arm=None):
    """Pure-data binding descriptor, including every lossy transfer choice.

    Unknown targets get a descriptor so the catalog can explain pending support;
    they cannot pass the runtime bridge's source/target validation.
    """
    robot_id = robot_id if isinstance(robot_id, str) else None
    reference_points = {
        "libero": SOURCE_REFERENCE_POINT,
        "maniskill": {"panda": "panda_hand_tcp", "panda_wristcam": "panda_hand_tcp",
                      "fetch": "gripper_link"}.get(robot_id, "unsupported_controller"),
        "simpler": {"google_robot_static": "link_gripper_tcp", "widowx": "ee_gripper_link",
                    "widowx_sink_camera_setup": "ee_gripper_link"}.get(robot_id, "unsupported_controller"),
        "robocasa": "gripper0_right_grip_site" if robot_id == "PandaOmron" else "unsupported_controller",
        "robotwin": f"native_{controlled_arm}_ee_reference" if controlled_arm in {"left", "right"}
                    and robot_id == "aloha-agilex" else "unsupported_controller",
    }
    native = benchmark == "libero"
    return {
        "arm_state": "arm", "gripper_state": "gripper", "gripper_joints_state": "gripper_joints",
        "front_camera_role": "front", "wrist_camera_role": "wrist",
        "camera_fallback": "forbidden" if native else "reuse_real_camera",
        "image_resize": "native_256_exact" if native else "preserve_aspect_pad_256",
        "frame_strategy": "native_libero_world" if native else "virtual_libero_world_from_target_base",
        "target_frame": "world" if benchmark in {"libero", "robotwin"} else "robot_base",
        "target_reference_point": reference_points.get(benchmark, "unsupported_controller"),
        "source_reference_point": SOURCE_REFERENCE_POINT,
        "reference_point_strategy": "native_exact" if native else "experimental_identity_tcp",
        "quaternion_strategy": "native_exact" if native else "nearest_source_reference_hemisphere",
        "gripper_strategy": "native_joint_positions" if native else "virtual_panda_from_measured_opening",
        "source_reference": copy.deepcopy(SOURCE_REFERENCE),
        "source_world_from_robot_base": copy.deepcopy(SOURCE_REFERENCE["world_from_robot_base"]),
        "quaternion_reference_xyzw": list(SOURCE_REFERENCE["quaternion_reference_xyzw"]),
        "calibration": "native_source" if native else "virtual_frame_and_tcp_assumption_not_physical_calibration",
    }


def action_mapping():
    return {
        "source_profile": SOURCE_ACTION_PROFILE,
        "source_control_period_s": .05,
        "source_translation_scale_m": .05,
        "source_rotation_scale_rad": .5,
        "frame_strategy": "inverse_observation_frame_rotation",
        "reference": "measured",
        "gripper_kind": "gripper_direction",
        "gripper_positive": "close",
        "gripper_zero": "hold",
    }


def _checked_mapping(observation, plan):
    from local_platform.integration.schema import validate_observation
    validate_observation(observation)
    if plan.get("checkpoint_profile") != CHECKPOINT_PROFILE:
        raise ValueError("Unregistered checkpoint observation bridge")
    expected = mapping_for_benchmark(plan.get("benchmark_id"), plan.get("robot_id"), plan.get("controlled_arm"))
    if plan.get("observation_mapping") != expected or plan.get("action_mapping") != action_mapping():
        raise ValueError("Checkpoint mapping differs from its frozen physical semantics")
    if expected["target_reference_point"] == "unsupported_controller":
        raise ValueError("Checkpoint mapping has no registered target reference point")
    provenance = observation["provenance"]
    for source_key, target_key in (("benchmark", "benchmark_id"), ("robot", "robot_id"),
                                   ("controlled_arm", "controlled_arm")):
        if provenance.get(source_key) != plan.get(target_key):
            raise ValueError(f"Observation {source_key} differs from the checkpoint binding")
    state = observation["state"]
    arm, gripper = state.get(expected["arm_state"], {}), state.get(expected["gripper_state"], {})
    if (arm.get("kind") != "ee_pose" or arm.get("frame") != expected["target_frame"]
            or arm.get("reference_point") != expected["target_reference_point"]):
        raise ValueError("Observation arm frame/reference point differs from the checkpoint mapping")
    if gripper.get("kind") != "gripper_opening":
        raise ValueError("Checkpoint requires a measured gripper opening")
    if not expected["frame_strategy"] == "native_libero_world" and "world_from_robot_base" not in observation["frames"]:
        raise ValueError("Transfer requires a measured world_from_robot_base transform")
    return expected


def _multiply(left, right):
    import numpy as np
    lv, lw, rv, rw = left[:3], left[3], right[:3], right[3]
    return np.r_[lw * rv + rw * lv + np.cross(lv, rv), lw * rw - np.dot(lv, rv)]


def _matrix_quaternion(matrix):
    """Unit xyzw quaternion from a proper rotation, with no hemisphere choice."""
    import numpy as np
    m = np.asarray(matrix, dtype=np.float64)
    # The symmetric eigenproblem is stable at pi, unlike trace-only formulas.
    k = np.array([[m[0, 0]-m[1, 1]-m[2, 2], m[0, 1]+m[1, 0], m[0, 2]+m[2, 0], m[2, 1]-m[1, 2]],
                  [m[0, 1]+m[1, 0], m[1, 1]-m[0, 0]-m[2, 2], m[1, 2]+m[2, 1], m[0, 2]-m[2, 0]],
                  [m[0, 2]+m[2, 0], m[1, 2]+m[2, 1], m[2, 2]-m[0, 0]-m[1, 1], m[1, 0]-m[0, 1]],
                  [m[2, 1]-m[1, 2], m[0, 2]-m[2, 0], m[1, 0]-m[0, 1], np.trace(m)]])
    _, vectors = np.linalg.eigh(k)
    return vectors[:, -1]


def _source_from_observation_frame(observation, mapping):
    import numpy as np
    if mapping["frame_strategy"] == "native_libero_world":
        return np.eye(4)
    source_from_base = np.asarray(mapping["source_world_from_robot_base"], dtype=np.float64)
    if observation["state"][mapping["arm_state"]]["frame"] == "robot_base":
        return source_from_base
    world_from_base = np.asarray(observation["frames"]["world_from_robot_base"], dtype=np.float64)
    return source_from_base @ np.linalg.inv(world_from_base)


def _image(camera, native):
    import numpy as np
    pixels = camera["data"]
    if native:
        if camera["orientation"] != "libero_raw" or pixels.shape != (256, 256, 3):
            raise ValueError("Native LIBERO checkpoint input requires its exact raw 256 RGB cameras")
        return np.ascontiguousarray(pixels)
    if camera["orientation"] != "upright":
        raise ValueError("Transferred cameras must explicitly provide upright RGB pixels")
    if pixels.shape[:2] != (256, 256):
        from PIL import Image
        height, width = pixels.shape[:2]
        scale = 256 / max(height, width)
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        resized = Image.fromarray(pixels).resize(size, Image.Resampling.BILINEAR)
        canvas = Image.new("RGB", (256, 256), (0, 0, 0))
        canvas.paste(resized, ((256 - size[0]) // 2, (256 - size[1]) // 2))
        pixels = np.asarray(canvas)
    # Existing native model adapters each own their documented 180-degree flip.
    return np.ascontiguousarray(pixels[::-1, ::-1])


def prepare_observation(observation, plan):
    """Construct checkpoint tensors only at the algorithm process boundary."""
    import numpy as np
    mapping = _checked_mapping(observation, plan)
    native = mapping["frame_strategy"] == "native_libero_world"
    cameras = {camera["role"]: camera for camera in observation["images"].values()}
    front = cameras.get(mapping["front_camera_role"])
    if front is None:
        raise ValueError("Checkpoint requires a real front camera")
    wrist = cameras.get(mapping["wrist_camera_role"])
    if wrist is None:
        if mapping["camera_fallback"] != "reuse_real_camera":
            raise ValueError("Checkpoint requires a real wrist camera")
        wrist = front
    state = observation["state"]
    pose = np.asarray(state[mapping["arm_state"]]["values"], dtype=np.float64)
    position, quaternion = pose[:3], pose[3:]
    if not native:
        transform = _source_from_observation_frame(observation, mapping)
        position = transform[:3, :3] @ position + transform[:3, 3]
        quaternion = _multiply(_matrix_quaternion(transform[:3, :3]), quaternion)
        quaternion /= np.linalg.norm(quaternion)
        reference = np.asarray(mapping["quaternion_reference_xyzw"])
        alignment = float(np.dot(quaternion, reference))
        if alignment < 0 or (alignment == 0 and quaternion[np.argmax(np.abs(quaternion))] < 0):
            quaternion = -quaternion
    if native:
        joints = state.get(mapping["gripper_joints_state"], {})
        if (joints.get("kind") != "joint_position" or joints.get("units") != "m"
                or joints.get("joint_names") != SOURCE_GRIPPER_JOINTS):
            raise ValueError("Native LIBERO requires its ordered measured Panda finger joints")
        gripper = np.asarray(joints["values"], dtype=np.float32)
    else:
        opening = state[mapping["gripper_state"]]["values"][0]
        gripper = np.asarray([.04 * opening, -.04 * opening], dtype=np.float32)
    return {"agentview_image": _image(front, native),
            "robot0_eye_in_hand_image": _image(wrist, native),
            "robot0_eef_pos": position.astype(np.float32),
            "robot0_eef_quat": quaternion.astype(np.float32),
            "robot0_gripper_qpos": gripper}


def decode_actions(chunk, observation, plan):
    """Decode native source commands into frame-correct physical action groups."""
    import numpy as np
    from local_platform.integration.schema import validate_action
    mapping = _checked_mapping(observation, plan)
    actions = np.asarray(chunk, dtype=np.float32)
    if (actions.ndim != 2 or actions.shape[1] != 7 or not 1 <= actions.shape[0] <= 100
            or not np.isfinite(actions).all() or np.any(np.abs(actions) > 1.000001)):
        raise ValueError("Invalid finite bounded LIBERO action chunk")
    target_from_source = _source_from_observation_frame(observation, mapping)[:3, :3].T
    arm = observation["state"][mapping["arm_state"]]
    conversion = plan["action_mapping"]
    result = []
    for action in actions:
        position = target_from_source @ (action[:3].astype(np.float64) * conversion["source_translation_scale_m"])
        rotation = target_from_source @ (action[3:6].astype(np.float64) * conversion["source_rotation_scale_rad"])
        command = {"schema_version": "robot-action.v1", "groups": [
            {"name": "arm", "kind": "ee_delta_pose", "values": np.r_[position, rotation].tolist(),
             "frame": arm["frame"], "reference": "measured", "reference_point": arm["reference_point"], "units": "m,rad"},
            {"name": "gripper", "kind": "gripper_direction", "values": [float(np.sign(action[6]))],
             "units": "direction", "positive": "close"}],
            "sample_period_s": conversion["source_control_period_s"],
            "source": {"profile": SOURCE_ACTION_PROFILE, "values": action.tolist()}}
        result.append(validate_action(command))
    return result


def native_fixture_observation(raw, instruction):
    """Complete generic fixture for the native input/physical output parity gate."""
    import numpy as np
    return {"schema_version": "robot-observation.v1", "images": {
                "agentview": {"data": raw["agentview_image"], "role": "front", "orientation": "libero_raw"},
                "eye_in_hand": {"data": raw["robot0_eye_in_hand_image"], "role": "wrist", "orientation": "libero_raw"}},
            "state": {
                "arm": {"kind": "ee_pose", "values": np.r_[raw["robot0_eef_pos"], raw["robot0_eef_quat"]].tolist(),
                        "frame": "world", "reference_point": SOURCE_REFERENCE_POINT, "units": "m,xyzw"},
                "gripper": {"kind": "gripper_opening",
                            "values": [float(np.clip(np.abs(raw["robot0_gripper_qpos"]).mean() / .04, 0, 1))], "units": "fraction"},
                "gripper_joints": {"kind": "joint_position", "values": raw["robot0_gripper_qpos"].tolist(),
                                   "joint_names": list(SOURCE_GRIPPER_JOINTS), "units": "m"}},
            "frames": {"world_from_robot_base": copy.deepcopy(SOURCE_REFERENCE["world_from_robot_base"])},
            "instruction": instruction,
            "provenance": {"benchmark": "libero", "robot": "Panda", "controlled_arm": "right",
                           "fixture_sha256": SOURCE_REFERENCE["fixture_sha256"]}}
