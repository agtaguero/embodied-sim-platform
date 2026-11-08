"""The three frozen LIBERO checkpoints' boundary to physical robot IO.

Simulator adapters do not construct checkpoint tensors or decode controller
units. Only native LIBERO observations are registered; no virtual robot transfer
or replacement camera is accepted. The measured reference remains shared with
the separate resource-evaluation contract.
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
    """Descriptor for the registered native LIBERO Panda boundary."""
    if benchmark != "libero" or robot_id != "Panda" or controlled_arm != "right":
        raise ValueError("LIBERO checkpoint mapping requires native LIBERO Panda/right")
    return {
        "arm_state": "arm", "gripper_state": "gripper", "gripper_joints_state": "gripper_joints",
        "front_camera_role": "front", "wrist_camera_role": "wrist",
        "camera_fallback": "forbidden", "image_resize": "native_256_exact",
        "frame_strategy": "native_libero_world", "target_frame": "world",
        "target_reference_point": SOURCE_REFERENCE_POINT, "source_reference_point": SOURCE_REFERENCE_POINT,
        "reference_point_strategy": "native_exact", "quaternion_strategy": "native_exact",
        "gripper_strategy": "native_joint_positions",
        "source_reference": copy.deepcopy(SOURCE_REFERENCE),
        "source_world_from_robot_base": copy.deepcopy(SOURCE_REFERENCE["world_from_robot_base"]),
        "quaternion_reference_xyzw": list(SOURCE_REFERENCE["quaternion_reference_xyzw"]),
        "calibration": "native_source",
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
    return expected


def _image(camera):
    import numpy as np
    pixels = camera["data"]
    if camera["orientation"] != "libero_raw" or pixels.shape != (256, 256, 3):
        raise ValueError("Native LIBERO checkpoint input requires its exact raw 256 RGB cameras")
    return np.ascontiguousarray(pixels)


def prepare_observation(observation, plan):
    """Construct checkpoint tensors only at the algorithm process boundary."""
    import numpy as np
    mapping = _checked_mapping(observation, plan)
    cameras = {camera["role"]: camera for camera in observation["images"].values()}
    front = cameras.get(mapping["front_camera_role"])
    if front is None:
        raise ValueError("Checkpoint requires a real front camera")
    wrist = cameras.get(mapping["wrist_camera_role"])
    if wrist is None:
        raise ValueError("Checkpoint requires a real wrist camera")
    state = observation["state"]
    pose = np.asarray(state[mapping["arm_state"]]["values"], dtype=np.float64)
    position, quaternion = pose[:3], pose[3:]
    joints = state.get(mapping["gripper_joints_state"], {})
    if (joints.get("kind") != "joint_position" or joints.get("units") != "m"
            or joints.get("joint_names") != SOURCE_GRIPPER_JOINTS):
        raise ValueError("Native LIBERO requires its ordered measured Panda finger joints")
    gripper = np.asarray(joints["values"], dtype=np.float32)
    return {"agentview_image": _image(front),
            "robot0_eye_in_hand_image": _image(wrist),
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
    arm = observation["state"][mapping["arm_state"]]
    conversion = plan["action_mapping"]
    result = []
    for action in actions:
        position = action[:3].astype(np.float64) * conversion["source_translation_scale_m"]
        rotation = action[3:6].astype(np.float64) * conversion["source_rotation_scale_rad"]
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
