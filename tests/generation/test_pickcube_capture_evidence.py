"""PickCube raw data, native predicate and candidate receipt contracts."""
from types import SimpleNamespace
import time

import numpy as np

from local_platform.data_assets.dataset import read_episode, source_fingerprint
from local_platform.generation import capture_pickcube
from local_platform.generation.capture_input import worker_packet
from local_platform.generation.capture_maniskill import ManiSkillCapture
from local_platform.generation.native import EpisodeBuffer


def observation(z=.02, grasped=False, placed=False, static=True):
    pose = np.array([[.1, .2, z, 1., 0., 0., 0.]], np.float32)
    goal = np.array([[.1, .2, .12]], np.float32)
    rgb = np.arange(18, dtype=np.uint8).reshape(1, 2, 3, 3)
    qpos = np.arange(9, dtype=np.float32).reshape(1, 9)
    sensor = {'intrinsic_cv': np.eye(3)[None], 'extrinsic_cv': np.eye(4)[None, :3],
              'cam2world_gl': np.eye(4)[None]}
    raw = {'agent': {'qpos': qpos, 'qvel': qpos * 0}, 'extra': {'is_grasped': np.array([grasped]),
           'tcp_pose': pose, 'goal_pos': goal}, 'sensor_param': {'base_camera': sensor},
           'sensor_data': {'base_camera': {'rgb': rgb}}}
    sim = {'actors': {'cube': np.concatenate([pose, np.zeros((1, 6))], axis=1), 'goal_site': pose.copy()},
           'articulations': {'panda': qpos}}
    flags = dict(is_grasped=grasped, is_obj_placed=placed, is_robot_static=static, success=placed and static)
    info = {k: np.array([v]) for k, v in flags.items()}
    info['elapsed_steps'] = np.array([0], dtype=np.int64)
    robot = SimpleNamespace(get_drive_targets=lambda: qpos, get_drive_velocities=lambda: qpos * 0)
    native = SimpleNamespace(agent=SimpleNamespace(robot=robot), get_state_dict=lambda: sim, evaluate=lambda: info)
    frame, mapping = capture_pickcube.capture_frame(native, raw, info)
    frame['state__object_pose_world_wxyz'] = pose[0]
    frame['state__goal_pose_world_wxyz'] = np.r_[goal[0], pose[0, 3:]]
    return native, raw, sim, frame, mapping


def test_every_raw_field_maps_losslessly_and_device_input_retains_precision():
    native, raw, sim, frame, mapping = observation(grasped=True)
    for tree, fields in ((raw, mapping['raw_observation_fields']), (sim, mapping['native_state_fields'])):
        for path, name in fields.items():
            value = tree
            for component in path.split('/'):
                value = value[component]
            np.testing.assert_array_equal(frame[name], value[0], strict=True)
    assert set(mapping['raw_observation_fields']) == {
        'agent/qpos', 'agent/qvel', 'extra/is_grasped', 'extra/tcp_pose', 'extra/goal_pos',
        'sensor_param/base_camera/intrinsic_cv', 'sensor_param/base_camera/extrinsic_cv',
        'sensor_param/base_camera/cam2world_gl', 'sensor_data/base_camera/rgb'}
    assert set(mapping['native_state_fields']) == {'actors/cube', 'actors/goal_site', 'articulations/panda'}
    assert frame['state__is_grasped'] and not frame['state__success']
    np.testing.assert_array_equal(frame['state__drive_position_target'], native.agent.robot.get_drive_targets()[0])
    packet = worker_packet({'protocol': 'local-capture-input.v2', 'sequence': 7, 'deadman': True, 'arm': 'single',
                            'frame': 'world', 'velocity_m_s': [.01234567890123, 0., -.07], 'angular_velocity_rad_s': [0.]*3,
                            'gripper': .0987654321098}, 'local-capture-input.v2')
    capture = ManiSkillCapture.__new__(ManiSkillCapture)
    capture.pickcube = True
    commands = capture.device_commands(packet)
    np.testing.assert_array_equal(commands['command__device_velocity_world_m_s'], packet.velocity_m_s)
    assert commands['command__device_gripper_normalized'] == packet.gripper


def test_grasp_lift_and_placement_are_distinct_and_final_native_flags_survive_readback(tmp_path):
    native, _, _, first, layout = observation()
    capture = SimpleNamespace(buffer=EpisodeBuffer(6, 1024**2, time.monotonic() + 30), native=native,
        _budget=lambda: None, physics_steps=0, provenance={}, profile=layout,
        spec={'id': 'cap-test', 'capture_code_sha256': 'code',
              'recipe': {'task_id': 'PickCube-v1', 'identity_sha256': 'recipe'},
              'request': {'split': 'TRAIN', 'seed': 42, 'device': 'keyboard_mouse', 'max_bytes': 1024**2}})
    capture.buffer.reset(first)
    empty = capture_pickcube.finish(capture, tmp_path)
    assert empty['quality']['reason'] == 'empty_trajectory' and empty['episode_path'] is None
    capture.native, _, _, lifted, _ = observation(.08, grasped=True)
    command = {'command__environment_action': np.array([0., 0., .04, -1.], np.float32)}
    capture.buffer.append(command, lifted, .5, False, False, 50_000_000)
    capture.physics_steps = 5
    early = capture_pickcube.finish(capture, tmp_path)
    assert early['episode_path'] is None and not (tmp_path / 'episodes').exists()
    assert early['quality']['reason'] == 'native_task_failure'
    assert early['quality']['predicate'] == {'is_grasped': True, 'is_obj_placed': False,
                                            'is_robot_static': True, 'success': False}
    assert early['quality']['grasped_frames'] == 1 and early['quality']['peak_grasped_lift_m'] > .05
    capture.native, _, _, placed, _ = observation(.12, grasped=False, placed=True)
    capture.buffer.append(command, placed, 1., True, True, 100_000_000)
    capture.physics_steps = 10
    result = capture_pickcube.finish(capture, tmp_path)
    meta, arrays = read_episode(tmp_path, result['episode_path'])
    assert meta['sha256'] == result['episode_sha256']
    assert source_fingerprint(meta, arrays) == result['recording_sha256']
    assert meta['quality']['accepted'] and not meta['quality']['predicate']['is_grasped']
    assert meta['quality']['goal_distance_m'] == 0
    np.testing.assert_array_equal(arrays['state__is_grasped'], [False, True, False])
    np.testing.assert_array_equal(arrays['terminated'], [False, True])
    np.testing.assert_array_equal(arrays['truncated'], [False, True])
