"""Task-port admission, source geometry and native control semantics."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from local_platform.generation.native_ports.assets import read_manifest
from local_platform.generation.native_ports.task import drive_targets, scene, success


@pytest.fixture
def snapshot(tmp_path):
    files = {"panda.urdf": '<robot><link><visual><geometry><mesh filename="visual.obj"/></geometry></visual></link></robot>',
             "panda.srdf": "<robot/>", "visual.obj": "v 0 0 0\n"}
    for name, contents in files.items():
        (tmp_path / name).write_text(contents)
    entry = {"mesh": "visual.obj", "texture": None, "rgba": [1, 1, 1, 1]}
    value = {"schema_version": "maniskill-native-port-assets.v1", "task_id": "PushCube-v1", "robot_id": "panda",
             "source_version": "3.0.1",
             "files": {name: hashlib.sha256((tmp_path/name).read_bytes()).hexdigest() for name in files},
             "robot_visuals": [entry], "table_visuals": [entry]}
    (tmp_path / "manifest.json").write_text(json.dumps(value))
    return tmp_path


def test_native_gripper_mapping_preserves_negative_closing_target():
    assert drive_targets(np.r_[np.arange(7), -1])[-2:].tolist() == [-.01, -.01]
    np.testing.assert_allclose(drive_targets(np.r_[np.zeros(7), 1])[-2:], [.04, .04])
    np.testing.assert_allclose(drive_targets(np.r_[np.zeros(7), 0])[-2:], [.015, .015])
    np.testing.assert_array_equal(drive_targets(np.r_[np.arange(7), -1])[:7], np.arange(7))
    with pytest.raises(ValueError):
        drive_targets(np.full(8, np.nan))
    with pytest.raises(ValueError):
        drive_targets(np.zeros(9))


def test_success_uses_exact_source_strict_inequalities_without_extra_speed_gate():
    assert success([.099, 0, .0249], [0, 0, .001])
    assert not success([.1, 0, .02], [0, 0, .001])
    assert not success([0, 0, .025], [0, 0, .001])
    assert not success([np.nan, 0, .02], [0, 0, .001])


def test_scene_preserves_native_support_and_goal_relation_without_seed_equivalence_claim():
    for seed in range(20):
        value = scene(seed)
        cube = np.asarray(value["cube_position_m"])
        assert np.all(np.abs(cube[:2]) <= .1) and cube[2] == .02
        np.testing.assert_allclose(np.asarray(value["goal_position_m"])[:2] - cube[:2], [.2, 0])
        assert value["initial_qpos"][-2:] == [.04, .04]
        assert value == scene(seed)
        assert "not native seed-equivalent" in value["sampling"]


@pytest.mark.parametrize("backend", ["mujoco", "isaacsim"])
def test_initial_physical_success_cannot_be_published_as_a_generated_demonstration(tmp_path, backend):
    from local_platform.generation.native_ports import generate_with_engine
    closed = []

    class AlreadySuccessfulEngine:
        def __init__(self, directory, settings, expected_sha256, *, rgb):
            self.settings = settings

        def frame(self):
            goal = self.settings["goal_position_m"]
            return {"state__cube_pose_world_wxyz": np.r_[goal[:2], .02, 1., 0., 0., 0.]}

        def step(self, action):
            raise AssertionError("An already successful reset must not advance physics")

        def close(self):
            closed.append(True)

    spec = {"sha256": "test-plan", "recipe": {"backend_id": backend, "task_id": "PushCube-v1",
            "robot_id": "panda", "control_mode": "pd_joint_pos", "method": "SCRIPT_PLANNER"},
            "execution": {"native_port_asset_root": "/unused", "native_port_asset_sha256": "unused"},
            "request": {"seed": 42, "max_candidates": 1, "target_episodes": 1, "max_steps": 10,
                        "max_wall_seconds": 10, "max_bytes": 1048576}}
    result = generate_with_engine(spec, tmp_path, lambda *args, **kwargs: None, AlreadySuccessfulEngine)
    assert result["accepted_episodes"] == 0
    assert result["candidates"][0]["reason"] == "already_successful_initial_state"
    assert closed == [True]
    assert not list(tmp_path.glob("episodes/*"))


def test_snapshot_rejects_mutation_and_changed_frozen_manifest(snapshot):
    _, sha = read_manifest(snapshot)
    read_manifest(snapshot, sha)
    with pytest.raises(ValueError, match="manifest differs"):
        read_manifest(snapshot, "0" * 64)
    (snapshot / "visual.obj").write_text("changed")
    with pytest.raises(ValueError, match="file differs"):
        read_manifest(snapshot)


@pytest.mark.parametrize("field", ["robot_visuals", "table_visuals"])
def test_visual_references_must_be_hash_checked_snapshot_members(snapshot, field):
    path = snapshot / "manifest.json"
    value = json.loads(path.read_text())
    value[field][0]["mesh"] = "../outside.obj"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="outside the verified snapshot"):
        read_manifest(snapshot)


def test_xml_mesh_references_cannot_escape_snapshot_even_with_valid_file_checksum(snapshot):
    path = snapshot / "panda.urdf"
    path.write_text(path.read_text().replace("visual.obj", "/etc/passwd"))
    manifest = json.loads((snapshot / "manifest.json").read_text())
    manifest["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (snapshot / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="outside the verified snapshot"):
        read_manifest(snapshot)


def test_real_asset_model_preserves_joint_frames_mass_and_finger_directions():
    from local_platform.generation.native_ports.mujoco_engine import MujocoEngine
    directory = Path(__file__).resolve().parents[1] / ".runtimes/assets/generation-native-ports/maniskill-panda-push-v1"
    if not directory.is_dir():
        pytest.skip("Run the offline original-asset preparation for native model checks")
    engine = MujocoEngine(directory, scene(42), rgb=False)
    model = engine.model
    assert model.nq == 16 and model.nv == 15
    assert model.nmesh > 30  # Both original collision meshes and full visual meshes.
    np.testing.assert_allclose(model.body("panda_link0").pos, [-.615, 0, 0], atol=1e-14)
    np.testing.assert_allclose(model.body("panda_hand_tcp").pos, [0, 0, .1034], atol=1e-14)
    assert model.body("cube").mass[0] == pytest.approx(.064)
    np.testing.assert_allclose(model.joint("panda_finger_joint1").axis, [0, 1, 0])
    np.testing.assert_allclose(model.joint("panda_finger_joint2").axis, [0, -1, 0])
    assert model.nexclude > 30
    original = engine.data.qpos.copy()
    action = np.r_[original[:7], -1]
    engine.step(action)
    assert engine.steps == 5 and engine.data.time == pytest.approx(.05)
    assert np.any(np.abs(engine.data.qpos[7:9] - original[7:9]) > 1e-6)
    np.testing.assert_allclose(engine.data.ctrl[-2:], [-.01, -.01])
    engine.close()


def test_native_panda_frames_match_current_joint_and_free_body_state():
    """A frame must not combine integrated qpos with pre-integration poses."""
    from local_platform.generation.native_ports.mujoco_engine import MujocoEngine
    directory = Path(__file__).resolve().parents[1] / ".runtimes/assets/generation-native-ports/maniskill-panda-push-v1"
    if not directory.is_dir():
        pytest.skip("Run the offline original-asset preparation for native model checks")
    engine = MujocoEngine(directory, scene(42), rgb=False)
    reference = engine.mj.MjData(engine.model)
    cube_joint = engine.model.body_jntadr[engine.cube]
    cube_qpos = engine.model.jnt_qposadr[cube_joint]

    class ReadOnlyRenderer:
        def update_scene(self, data, camera):
            assert camera == "base_camera"
            np.testing.assert_allclose(data.xpos[engine.tcp], reference.xpos[engine.tcp], atol=1e-12, rtol=0)
            np.testing.assert_allclose(data.xpos[engine.cube], data.qpos[cube_qpos:cube_qpos+3], atol=1e-12, rtol=0)

        def render(self):
            return np.zeros((128, 128, 3), dtype=np.uint8)

        def close(self):
            pass

    engine.renderer = ReadOnlyRenderer()
    initial_q = engine.data.qpos[:7].copy()
    try:
        for index in range(21):
            if index:
                action = np.r_[initial_q + .02*np.sin(index/5), -1.]
                engine.step(action)
            qpos, qvel = engine.data.qpos.copy(), engine.data.qvel.copy()
            timestamp, steps = float(engine.data.time), engine.steps
            reference.qpos[:] = qpos
            reference.qvel[:] = qvel
            engine.mj.mj_forward(engine.model, reference)
            frame = engine.frame()
            np.testing.assert_allclose(frame["state__tcp_position_world_m"], reference.xpos[engine.tcp], atol=1e-12, rtol=0)
            np.testing.assert_allclose(frame["state__cube_pose_world_wxyz"], qpos[cube_qpos:cube_qpos+7], atol=1e-12, rtol=0)
            np.testing.assert_array_equal(frame["obs__qpos"], qpos[:9])
            np.testing.assert_array_equal(frame["obs__qvel"], qvel[:9])
            np.testing.assert_array_equal(engine.data.qpos, qpos)
            np.testing.assert_array_equal(engine.data.qvel, qvel)
            assert timestamp == engine.data.time == pytest.approx(index*.05)
            assert engine.steps == steps == index*5
    finally:
        engine.close()
