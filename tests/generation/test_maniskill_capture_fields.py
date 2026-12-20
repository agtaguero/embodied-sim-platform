"""Check the recorded Panda controls against the real writer and the export reader."""

from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.data_assets.dataset import publish_dataset, read_episode
from local_platform.generation.capture_input import WorkerInput
from local_platform.generation.capture_maniskill import ManiSkillCapture
from local_platform.generation.capture_native import NativeCaptureSession
from local_platform.generation.lerobot_export import inspect_source


@pytest.mark.parametrize("task, count", [("PushCube-v1", 8), ("PickCube-v1", 12)])
def test_recorded_commands_include_only_the_units_for_this_task(tmp_path, task, count):
    # Exercise the actual step, device packet, finish and episode writers without loading SAPIEN.
    session = ManiSkillCapture.__new__(ManiSkillCapture)
    spec = dict(id="capture", capture_code_sha256="c" * 64,
                recipe=dict(capture_backend="maniskill", task_id=task, identity_sha256="a" * 64),
                request=dict(device="external", split="DEV", seed=7, max_bytes=1024**2, max_steps=3, max_wall_seconds=30))
    NativeCaptureSession.__init__(session, spec)
    session.pickcube = task == "PickCube-v1"
    session.profile.update(robot_id="panda", control_mode="pd_ee_delta_pos", control_frequency_hz=20)
    session.dt, session.physics_dt, session.substeps = .05, .01, 5
    pose = SimpleNamespace(raw_pose=np.array([[0., 0., 0., 1., 0., 0., 0.]]),
                           to_transformation_matrix=lambda: np.eye(4)[None])
    session.arm = SimpleNamespace(root_link=SimpleNamespace(pose=pose), _target_qpos=np.zeros((1, 7)))
    flags = dict(is_obj_placed=True, is_robot_static=True, is_grasped=False, success=True)
    gripper = SimpleNamespace(_target_qpos=np.zeros((1, 2)))
    agent = SimpleNamespace(tcp=SimpleNamespace(pose=pose), controller=SimpleNamespace(controllers={"gripper": gripper}))
    session.native = SimpleNamespace(agent=agent, evaluate=lambda: flags)
    session.env = SimpleNamespace(step=lambda action: ({}, 1., True, False, flags))
    frame = {"obs__rgb_base": np.arange(48, dtype=np.uint8).reshape(4, 4, 3),
             "state__object_pose_world_wxyz": pose.raw_pose[0], "state__goal_pose_world_wxyz": pose.raw_pose[0]}
    if session.pickcube:
        frame.update(state__drive_position_target=np.zeros(9), state__drive_velocity_target=np.zeros(9))
        frame.update({"state__" + key: np.asarray(v) for key, v in flags.items()})
    session.capture = lambda obs, info: frame
    session.buffer.reset(dict(frame, **({"state__success": np.asarray(False)} if session.pickcube else {})))
    packet = WorkerInput("local-capture-input.v2", 2, True, (.02, 0., 0.), "single", "world", (0., 0., 0.), -1.)
    session.advance(packet)
    path = session.finish(tmp_path)["episode_path"]
    meta, arrays = read_episode(tmp_path, path)
    commands = {key for key in arrays if key.startswith("command__")}
    assert len(commands) == count
    fields = meta["profile"]["command_fields"]
    assert fields.keys() == commands and all(field["units"] for field in fields.values())
    assert fields["command__device_velocity_world_m_s"]["units"] == "m/s"
    assert fields["command__arm_joint_position_target"]["units"] == "rad"
    assert ("command__device_deadman" in commands) == session.pickcube
    np.testing.assert_allclose(arrays["command__environment_action"], [[.01, 0., 0., -1.]])
    root = tmp_path / "datasets"
    publish_dataset(tmp_path, root, dict(id="one", task_id=task, status="READY"), [path])
    _, _, mapping, fps = inspect_source(root / "one")
    assert fps == 20 and {v["key"] for k, v in mapping.items() if k.startswith("action.")} == commands
