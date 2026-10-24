from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation.native_ycb import JOINTS, translated_tcp, validate_controller
from local_platform.generation.native_ycb.assets import tree_identity


def test_goal_translation_preserves_measured_grasp_offset_and_orientation():
    tcp = np.array([.13, -.2, .28, 0, 1, 0, 0])
    obj, goal = np.array([.1, -.19, .23]), np.array([-.08, .1, .4])
    result = translated_tcp(tcp, obj, goal)
    np.testing.assert_allclose(result[:3] - goal, tcp[:3] - obj)
    np.testing.assert_array_equal(result[3:], tcp[3:])
    np.testing.assert_array_equal(translated_tcp(tcp, obj, obj), tcp)


@pytest.mark.parametrize('tcp,obj,goal', [([0]*6, [0]*3, [0]*3), ([0]*7, [0]*2, [0]*3), ([0]*7, [0]*3, [0, np.nan, 0])])
def test_goal_translation_rejects_incomplete_or_nonfinite_state(tcp, obj, goal):
    with pytest.raises(ValueError):
        translated_tcp(tcp, obj, goal)


def test_asset_tree_freezes_all_bytes_but_validates_only_loaded_entry_graph(tmp_path):
    (tmp_path / 'mesh.stl').write_bytes(b'fixed mesh bytes')
    (tmp_path / 'robot.urdf').write_text('<robot><mesh filename="mesh.stl"/></robot>')
    (tmp_path / 'unused.urdf').write_text('<robot><mesh filename="retired-missing.stl"/></robot>')
    before = tree_identity(tmp_path, ('robot.urdf',))
    assert set(before['files']) == {'mesh.stl', 'robot.urdf', 'unused.urdf'}
    (tmp_path / 'mesh.stl').write_bytes(b'changed mesh byt')
    # Worker verification always hashes bytes afresh, even for same-size writes
    # occurring within one filesystem timestamp tick.
    after = tree_identity(tmp_path, ('robot.urdf',), fresh=True)
    assert before['sha256'] != after['sha256']
    with pytest.raises(ValueError, match='missing'):
        tree_identity(tmp_path, ('unused.urdf',), fresh=True)


@pytest.mark.parametrize('reference', ['../outside.stl', '/tmp/outside.stl', 'https://example.test/mesh.stl'])
def test_robot_resource_escape_is_rejected(tmp_path, reference):
    (tmp_path / 'robot.urdf').write_text(f'<robot><mesh filename="{reference}"/></robot>')
    with pytest.raises(ValueError):
        tree_identity(tmp_path, ('robot.urdf',))


def test_asset_symlink_and_invalid_xml_are_rejected(tmp_path):
    (tmp_path / 'robot.urdf').write_text('<robot>')
    with pytest.raises(ValueError, match='XML'):
        tree_identity(tmp_path, ('robot.urdf',))
    (tmp_path / 'robot.urdf').unlink()
    (tmp_path / 'mesh.stl').write_bytes(b'mesh')
    (tmp_path / 'linked.stl').symlink_to(tmp_path / 'mesh.stl')
    with pytest.raises(ValueError, match='regular'):
        tree_identity(tmp_path)


def native_controller(tmp_path):
    arm = NS(joint_names=JOINTS, normalize_action=False, use_delta=False, use_target=False,
             interpolate=False, lower=None, upper=None, drive_mode='force', stiffness=1000, damping=100, force_limit=100)
    grip = NS(normalize_action=True, use_delta=False, use_target=False, interpolate=False,
              lower=-.01, upper=.04, stiffness=1000, damping=100, force_limit=100)
    urdf = tmp_path / 'panda_v3.urdf'
    robot = NS(get_qlimits=lambda: np.array([[[-2, 2]]*9]))
    agent = NS(uid='panda_wristcam', urdf_path=str(urdf), robot=robot,
               controller=NS(controllers={'arm': NS(config=arm), 'gripper': NS(config=grip)}))
    native = NS(agent=agent, goal_thresh=.025,
                single_action_space=NS(shape=(8,), low=np.array([-2]*7+[-1]), high=np.array([2]*7+[1])))
    return native, {'urdf': str(urdf)}, arm, grip


def test_controller_requires_native_absolute_joint_gripper_and_goal_contract(tmp_path):
    native, assets, arm, grip = native_controller(tmp_path)
    validate_controller(native, assets)
    arm.use_delta = True
    with pytest.raises(ValueError, match='absolute'):
        validate_controller(native, assets)
    arm.use_delta = False
    grip.lower = 0
    with pytest.raises(ValueError, match='gripper'):
        validate_controller(native, assets)
    grip.lower = -.01
    native.goal_thresh = .1
    with pytest.raises(ValueError, match='threshold'):
        validate_controller(native, assets)


def test_native_ground_texture_is_frozen_and_worker_rejects_mutation(tmp_path):
    import json
    import struct
    from local_platform.generation.native_ycb.assets import asset_identity, verify_assets
    asset = tmp_path / 'runtime'
    package = tmp_path / 'mani_skill'
    ycb = asset / 'data/assets/mani_skill2_ycb'
    model = ycb / 'models/test_model'
    model.mkdir(parents=True)
    (ycb / 'info_pick_v0.json').write_text(json.dumps({'test_model': {}}))
    (model / 'textured.obj').write_text('v 0 0 0\n')
    (model / 'collision.ply').write_bytes(b'ply')
    robot = package / 'assets/robots/panda'
    robot.mkdir(parents=True)
    (robot / 'panda_v3.urdf').write_text('<robot/>')
    (robot / 'panda_v3.srdf').write_text('<robot/>')
    table = package / 'utils/scene_builder/table/assets'
    table.mkdir(parents=True)
    (table / 'table.glb').write_bytes(struct.pack('<4sIIII', b'glTF', 2, 24, 4, 0x4E4F534A) + b'{}  ')
    ground = package / 'utils/building/assets'
    ground.mkdir(parents=True)
    texture = ground / 'grid_texture.png'
    texture.write_bytes(b'original texture')
    frozen = asset_identity(asset, package / 'assets', fresh=True)
    assert 'grid_texture.png' in frozen['trees']['ground']['files']
    assert verify_assets(frozen) == frozen
    texture.write_bytes(b'modified texture')
    with pytest.raises(ValueError, match='frozen execution identity'):
        verify_assets(frozen)
    texture.unlink()
    with pytest.raises(ValueError):
        verify_assets(frozen)
