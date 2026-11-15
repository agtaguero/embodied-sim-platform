"""SO100 binding, asset closure and actual six-angle command recording."""
import json
import struct
import time
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import catalog
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.native_maniskill import RecordingEnv
from local_platform.generation.native_so100 import profile, validate_controller
from local_platform.generation.native_so100.assets import JOINTS, ROOTS, SOURCES, asset_identity, verify_assets


@pytest.fixture
def assets(tmp_path):
    root=tmp_path/'mani_skill'
    for name in ROOTS:
        (root/name).mkdir(parents=True)
    for name in SOURCES:
        path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('# pinned official source\n')
    joints=''.join(f'<joint name="{j}" type="revolute"><limit lower="-2" upper="2"/></joint>' for j in JOINTS)
    (root/ROOTS[0]/'so100.urdf').write_text('<robot>'+joints+'<mesh filename="mesh.stl"/></robot>')
    (root/ROOTS[0]/'so100.srdf').write_text('<robot/>')
    (root/ROOTS[0]/'mesh.stl').write_bytes(b'fixture leaf bytes')
    body=b'{"asset":{"version":"2.0"}}';body+=b' '*(-len(body)%4)
    (root/ROOTS[1]/'table.glb').write_bytes(struct.pack('<III',0x46546c67,2,len(body)+20)+struct.pack('<II',len(body),0x4e4f534a)+body)
    (root/ROOTS[2]/'grid_texture.png').write_bytes(b'fixture leaf bytes')
    return asset_identity(root/'assets')


def native(assets):
    limits=np.asarray(assets['joint_limits_rad'])
    config=NS(joint_names=JOINTS.copy(),normalize_action=False,use_delta=False,use_target=False,interpolate=False,
              drive_mode='force',lower=None,upper=None,stiffness=[1000]*6,damping=[100]*6,force_limit=100,friction=0)
    robot=NS(get_active_joints=lambda:[NS(name=j,type='revolute') for j in JOINTS])
    return NS(agent=NS(uid='so100',robot=robot,urdf_path=assets['urdf_path'],controller=NS(config=config)),
              single_action_space=NS(shape=(6,),low=limits[:,0].copy(),high=limits[:,1].copy()),control_freq=20,sim_freq=100)


def test_native_control_is_six_absolute_angles_including_gripper(assets):
    env=native(assets);validate_controller(env,assets)
    command=profile(env)['command_fields']['environment_action']
    assert command['joint_order']==JOINTS and command['units']==['rad']*6
    assert command['mode']=='absolute_joint_position'


@pytest.mark.parametrize('field,value',[('normalize_action',True),('use_delta',True),('use_target',True),
    ('interpolate',True),('drive_mode','acceleration'),('lower',-1),('stiffness',57_295),('force_limit',1000)])
def test_changed_controller_is_rejected(assets,field,value):
    env=native(assets);setattr(env.agent.controller.config,field,value)
    with pytest.raises(ValueError,match='SO100'):
        validate_controller(env,assets)


def test_reordered_joints_and_normalized_bounds_are_rejected(assets):
    env=native(assets);env.agent.robot.get_active_joints=lambda:[NS(name=j,type='revolute') for j in reversed(JOINTS)]
    with pytest.raises(ValueError,match='joint order'):
        validate_controller(env,assets)
    env=native(assets);env.single_action_space.low[:]=-1
    with pytest.raises(ValueError,match='bounds'):
        validate_controller(env,assets)


@pytest.mark.parametrize('name',[ROOTS[0]+'/mesh.stl',ROOTS[1]+'/table.glb',SOURCES[0]])
def test_asset_or_expert_mutation_invalidates_frozen_plan(assets,name):
    assert verify_assets(assets)==assets
    path=Path(assets['package_root'])/name
    if path.suffix=='.glb':
        path.unlink()
    else:
        path.write_bytes(path.read_bytes()+b'changed')
    with pytest.raises(ValueError,match='SO100|Source'):
        verify_assets(assets)


def test_urdf_resource_escape_and_link_are_rejected(assets,tmp_path):
    root=Path(assets['package_root']);urdf=Path(assets['urdf_path'])
    urdf.write_text(urdf.read_text().replace('mesh.stl','../../../outside.stl'))
    with pytest.raises(ValueError):
        asset_identity(root/'assets')
    urdf.write_text(urdf.read_text().replace('../../../outside.stl','mesh.stl'))
    mesh=urdf.parent/'mesh.stl';mesh.unlink();mesh.symlink_to(tmp_path/'outside.stl')
    with pytest.raises(ValueError):
        asset_identity(root/'assets')


def test_recording_retains_real_sixth_angle_and_terminal_frame():
    applied=[]
    frame=lambda value:{'obs__rgb':np.full((2,2,3),value,np.uint8),'obs__qpos':np.full(6,value,np.float32)}
    env=NS(single_action_space=NS(shape=(6,),low=np.full(6,-2.),high=np.full(6,2.)),control_timestep=.05)
    env.unwrapped=env;env.reset=lambda **kw:(frame(0),{})
    def step(action):
        applied.append(action.copy());return frame(1),1.,False,False,{'success':True}
    env.step=step
    data=EpisodeBuffer(10,100000,time.monotonic()+30)
    record=RecordingEnv(env,data,42,capture=lambda env,obs:obs);record.reset(seed=42)
    action=np.array([.2,-1.4,1.3,.6,2.1,-.8]);action[4]=1.8
    with pytest.raises(CandidateStop) as stop:
        record.step(action)
    assert stop.value.success
    out=data.finish();assert out['obs__qpos'].shape==(2,6)
    np.testing.assert_array_equal(out['command__environment_action'],applied)
    assert out['command__environment_action'][0,-1]==np.float32(-.8)


def test_so100_catalog_stays_closed_without_real_evidence(monkeypatch,assets):
    monkeypatch.setattr(catalog,'_runtime',lambda *args:dict(available=True,reason='',python='/fixed/python',
        source_path='/fixed/source',maniskill_package_asset_root=str(Path(assets['package_root'])/'assets')))
    monkeypatch.setattr(catalog,'_evidence',lambda:{})
    from local_platform.runners import robotwin,maniskill
    monkeypatch.setattr(robotwin,'source_identity',lambda *a:{'assets':{}})
    monkeypatch.setattr(robotwin,'asset_reason',lambda *a:'')
    monkeypatch.setattr(maniskill,'missing_assets',lambda *a:[])
    selected=next(i for i in catalog.get_catalog()['items'] if i['provider']=='maniskill_so100_motionplanning')
    assert not selected['available'] and selected['validation_evidence'] is None
    assert selected['execution']['so100_native_assets']==assets
