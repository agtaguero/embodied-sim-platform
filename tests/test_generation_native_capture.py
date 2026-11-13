"""CPU contract checks; these do not constitute native simulator evidence."""
import copy
import numpy as np
import pytest
from pydantic import ValidationError

from local_platform.generation.capture_catalog import controls, get_catalog
from local_platform.generation.capture_models import CaptureInputV2, CaptureLimit, parse_packet
from local_platform.generation.capture_maniskill import world_velocity_action
from local_platform.generation.capture_native import NativeCaptureSession
from local_platform.generation.dataset import read_episode, atomic_json


def packet(**changes):
    return dict(protocol='local-capture-input.v2', sequence=1, deadman=True, arm='single', frame='world',
                velocity_m_s=[.06, 0, 0], angular_velocity_rad_s=[0, 0, 0], gripper=1, **changes)


class FakeNative(NativeCaptureSession):
    success_definition = 'CPU fake only'
    def __init__(self):
        super().__init__({'id': 'cpu', 'capture_code_sha256': 'test',
                         'recipe': {'task_id': 'cpu', 'identity_sha256': 'test', 'capture_backend': 'maniskill', 'controls': controls('maniskill')},
                         'request': {'max_steps': 3, 'max_bytes': 1024**2, 'max_wall_seconds': 30, 'device': 'external', 'seed': 42, 'split': 'TRAIN'}})
        self.physics_dt = .01
        self.buffer.reset(self.frame())
    def frame(self):
        return {'obs__rgb_camera': np.arange(768, dtype=np.uint8).reshape(16,16,3), 'state__position': np.asarray([self.physics_steps], np.float32)}
    def advance(self, packet):
        self.physics_steps += 5
        self.success = True
        self.append(packet, {'command__environment_action': np.asarray([*packet.velocity_m_s, packet.gripper], np.float32)}, self.frame())
    def native_success(self):
        return self.success


@pytest.mark.parametrize('key,value', [('arm','both'),('frame','robot'),('gripper',1.01),('velocity_m_s',[float('nan'),0,0]),('angular_velocity_rad_s',[.6,0,0])])
def test_v2_rejects_ambiguous_unbounded_or_nonfinite_inputs(key,value):
    raw=packet(); raw[key]=value
    with pytest.raises((ValueError,ValidationError)):
        parse_packet(raw)


def test_v2_rejects_wrong_arm_and_unsupported_rotation_before_physics():
    capture=FakeNative()
    for changes in ({'arm':'left'}, {'angular_velocity_rad_s':[0,0,.1]}):
        raw=packet();raw.update(changes)
        with pytest.raises(ValueError):capture.step(raw)
    assert capture.physics_steps == capture.last_sequence == 0


def test_v2_duplicate_idle_and_t_plus_one(tmp_path):
    capture=FakeNative()
    idle=packet();idle['deadman']=False
    capture.step(idle)
    assert capture.physics_steps == 0
    raw=packet();raw['sequence']=2
    capture.step(raw);capture.step(raw)
    assert capture.physics_steps == 5
    raw['gripper']=-1
    with pytest.raises(ValueError):capture.step(raw)
    result=capture.finish(tmp_path)
    metadata,arrays=read_episode(tmp_path,result['episode_path'])
    assert metadata['T']==1 and arrays['state__position'].shape[0]==2
    assert arrays['command__device_sequence'].tolist()==[2]
    assert arrays['sim_time_ns'].tolist()==[0,50_000_000]
    assert metadata['provenance']['method']=='EXTERNAL_DEVICE_INPUT'
    assert not metadata['provenance']['task_expert_executed']
    assert metadata['provenance']['reset_count']==1


def test_finish_checks_current_success_not_latched_success(tmp_path):
    capture=FakeNative();capture.step(packet());capture.success=False
    assert capture.finish(tmp_path)['episode_path'] is None


def test_continuous_drive_limits_survive_strict_episode_json(tmp_path):
    from local_platform.generation.capture_robotwin import drive_limit_profile
    capture=FakeNative();capture.step(packet())
    capture.profile={'drive_target_limits':drive_limit_profile([[-np.inf,np.inf],[-2,2],[-.01,.045]])}
    result=capture.finish(tmp_path)
    metadata,_=read_episode(tmp_path,result['episode_path'])
    assert metadata['profile']['drive_target_limits']==[[None,None],[-2.,2.],[-.01,.045]]
    for invalid in ([[np.nan,1]],[[np.inf,np.inf]],[[-np.inf,-np.inf]],[[2,1]]):
        with pytest.raises(ValueError):drive_limit_profile(invalid)


@pytest.mark.parametrize('kind', ['memory','steps','wall','done'])
def test_native_budgets_prevent_physics(kind):
    capture=FakeNative()
    if kind=='memory':capture.buffer.max_bytes=capture.buffer.nbytes
    elif kind=='steps':capture.buffer.max_steps=0
    elif kind=='wall':capture.buffer.deadline=0
    else:capture.done=True
    with pytest.raises((CaptureLimit,ValueError)):capture.step(packet())
    assert capture.physics_steps==0


def test_native_maniskill_action_uses_world_to_root_and_actual_timestep():
    rotation=np.array([[0,-1,0],[1,0,0],[0,0,1]])
    action=world_velocity_action([.1,0,0],rotation,.02,-.5)
    np.testing.assert_allclose(action,[0,-.02,0,-.5],atol=1e-7)
    with pytest.raises(ValueError):world_velocity_action([1,0,0],np.eye(3),.2,1)


def test_capture_gate_is_independent_of_expert_evidence(tmp_path,monkeypatch):
    import local_platform.generation.capture_catalog as catalog
    monkeypatch.setattr(catalog,'EVIDENCE',tmp_path/'gates.json')
    monkeypatch.setattr(catalog,'code_identity',lambda backend:'frozen-code')
    source={'id':'robotwin.stack_blocks_two.clean.script.v1','task_id':'stack_blocks_two','benchmark_id':'robotwin',
            'backend_id':'sapien','provider':'robotwin_expert','method':'SCRIPT_PLANNER','robot_id':'aloha-agilex',
            'robotwin_task_config':'clean','control_mode':'native_dense_joint_position_velocity','identity_sha256':'expert-code',
            'available':False,'reason':'该任务／方法／后端尚未完成当前版本的完整轨迹生成验收',
            'validation_status':'dependencies_checked','execution':{'python':'/frozen/python'}}
    import local_platform.generation.capture_assets as assets
    monkeypatch.setattr(assets, 'robotwin_identity', lambda path: {'sha256': 'test'})
    source['execution']['source_path'] = '/frozen/source'
    before=get_catalog({'items':[source]})['items'][0]
    assert before['dependencies_available'] and not before['available']
    atomic_json(catalog.EVIDENCE,{'schema_version':'capture-capability-evidence.v1','recipes':{before['id']:{
        'identity_sha256':before['identity_sha256'],'status':'passed','accepted_episodes':1,'hardware_validated':[]}}})
    assert get_catalog({'items':[source]})['items'][0]['available']
    source['execution']['python']='/changed/python'
    assert not get_catalog({'items':[source]})['items'][0]['available']
    source['reason']='Missing assets'
    assert not get_catalog({'items':[source]})['items'][0]['dependencies_available']


def test_portable_capture_owns_runtime_and_evidence_without_generation(tmp_path, monkeypatch):
    import local_platform.generation.capture_catalog as catalog
    import local_platform.generation.catalog as generation
    monkeypatch.setattr(catalog, 'EVIDENCE', tmp_path/'gates.json')
    monkeypatch.setattr(catalog, 'code_identity', lambda backend: 'frozen-code')
    runtime = {'python': '/frozen/python', 'available': True, 'reason': ''}
    config = {'runtimes': {'generation-mujoco': {'python': '/frozen/python'}}}
    calls = []
    def probe(actual, runtime_id, packages, benchmark):
        calls.append((actual, runtime_id))
        return runtime.copy()
    monkeypatch.setattr(generation, '_runtime', probe)
    recipe = get_catalog({'items': []}, config)['items'][0]
    assert recipe['method'] == 'HUMAN_TELEOPERATION'
    assert 'provider' not in recipe and 'upstream_recipe_id' not in recipe
    assert recipe['dependencies_available'] and not recipe['available']
    assert calls == [(config, 'generation-mujoco')]
    atomic_json(catalog.EVIDENCE, {'schema_version': 'capture-capability-evidence.v1', 'recipes': {
        recipe['id']: {'identity_sha256': recipe['identity_sha256'], 'status': 'passed',
                       'accepted_episodes': 1, 'hardware_validated': []}}})
    assert get_catalog({'items': []}, config)['items'][0]['available']
    runtime['python'] = '/changed/python'
    assert not get_catalog({'items': []}, config)['items'][0]['available']
    runtime.update(available=False, reason='missing mujoco')
    assert not get_catalog({'items': []}, config)['items'][0]['dependencies_available']


def test_native_call_failure_is_terminal_even_before_counter_update():
    capture = FakeNative()
    def partial(packet):
        capture.native_execution_started = True
        raise ValueError('native observation failed after physics')
    capture.advance = partial
    with pytest.raises(RuntimeError, match='after advancing physics'):
        capture.step(packet())
    assert capture.last_sequence == 0


def test_panda_assets_reject_unsupported_mesh_and_bad_xml(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from local_platform.generation import capture_assets as assets
    monkeypatch.setattr(assets.subprocess,'run',lambda *a,**kw:SimpleNamespace(stdout=str(tmp_path)))
    (tmp_path/'mesh.obj').write_text('mtllib ../external.mtl')
    urdf=tmp_path/'panda_v2.urdf'
    urdf.write_text('<robot><mesh filename="mesh.obj"/></robot>')
    with pytest.raises(ValueError,match='format'):assets.panda_identity('/unused/python')
    urdf.write_text('<broken')
    with pytest.raises(ValueError,match='XML'):assets.panda_identity('/unused/python')


def test_panda_assets_reject_external_glb_resource(tmp_path,monkeypatch):
    import json,struct
    from types import SimpleNamespace
    from local_platform.generation import capture_assets as assets
    monkeypatch.setattr(assets.subprocess,'run',lambda *a,**kw:SimpleNamespace(stdout=str(tmp_path)))
    raw=json.dumps({'images':[{'uri':'../outside.png'}]}).encode()
    (tmp_path/'mesh.glb').write_bytes(struct.pack('<4sII',b'glTF',2,20+len(raw))+struct.pack('<II',len(raw),0x4e4f534a)+raw)
    (tmp_path/'panda_v2.urdf').write_text('<robot><mesh filename="mesh.glb"/></robot>')
    with pytest.raises(ValueError,match='external'):assets.panda_identity('/unused/python')


def test_worker_imports_without_control_plane_packages():
    import os,subprocess,sys
    code='''import importlib.abc,sys
class RejectControlPlane(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'pydantic','fastapi'}:
   raise ModuleNotFoundError('control-plane dependency forbidden: '+fullname)
sys.meta_path.insert(0,RejectControlPlane())
import local_platform.generation.capture_worker
import local_platform.generation.capture_maniskill
import local_platform.generation.capture_robotwin
'''
    result=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stderr


def test_parent_normalized_v2_packet_matches_dependency_minimal_worker():
    from local_platform.generation.capture_input import worker_packet
    raw=packet();normalized=CaptureInputV2.model_validate(raw).model_dump(mode='json')
    assert worker_packet(normalized,'local-capture-input.v2').model_dump(mode='json')==normalized
    wrong=dict(normalized,protocol='local-capture-input.v1')
    with pytest.raises(ValueError):worker_packet(wrong,'local-capture-input.v2')


def test_robotwin_gripper_drive_domain_differs_from_physical_qpos_limits():
    from types import SimpleNamespace
    from local_platform.generation.capture_robotwin import drive_target_limits
    joints=['arm_left','arm_right','finger_left','finger_left_mimic','finger_right','finger_right_mimic']
    physical=np.array([[-2,2],[-2,2],[0,.04765],[0,.04765],[0,.04765],[0,.04765]])
    robot=SimpleNamespace(left_gripper_scale=[-.01,.045],right_gripper_scale=[-.01,.045],
                          left_gripper=[('finger_left',1.,0.),('finger_left_mimic',1.,0.)],
                          right_gripper=[('finger_right',1.,0.),('finger_right_mimic',-1.,.01)])
    result=drive_target_limits(physical,joints,robot)
    np.testing.assert_array_equal(result[:2],physical[:2])
    np.testing.assert_allclose(result[2:5],np.tile([-.01,.045],(3,1)))
    np.testing.assert_allclose(result[5],[-.035,.02])
    assert np.all(physical[2:,0]==0)  # Physical stops were not relaxed.
    assert result[2,0] <= -.01 < physical[2,0]


def test_robotwin_packet_precomputes_fifteen_negative_gripper_targets_and_holds_other_arm(monkeypatch):
    from types import SimpleNamespace
    from local_platform.generation import capture_robotwin as backend
    from local_platform.generation.capture_input import worker_packet
    capture = backend.RoboTwinCapture.__new__(backend.RoboTwinCapture)
    capture.joints = ['left_arm', 'right_arm', 'left_finger', 'left_mimic', 'right_finger', 'right_mimic']
    capture.robot = SimpleNamespace(left_gripper_scale=[-.01,.045], right_gripper_scale=[-.01,.045],
        left_gripper=[('left_finger',1.,0.),('left_mimic',1.,0.)],
        right_gripper=[('right_finger',1.,0.),('right_mimic',1.,0.)])
    capture.position = np.array([.1,.2,.045,.045,.045,.045])
    capture.targets, capture.grippers = [object(), object()], [1.,1.]
    capture.physics_dt, capture.sapien = .004, None
    capture.bounds = backend.drive_target_limits(np.array([[-2,2],[-2,2],*[ [0,.04765] ]*4]),capture.joints,capture.robot)
    calls = []
    def inverse(q, targets, mask):
        calls.append(mask)
        return q.copy(), 0.
    capture.kin = SimpleNamespace(inverse=inverse, arms=[{'indices':[0]},{'indices':[1]}])
    monkeypatch.setattr(backend,'increment_pose',lambda pose,*args:pose)
    monkeypatch.setattr(backend,'pose_vector',lambda pose:np.array([0,0,0,1,0,0,0]))
    raw=packet();raw.update(arm='left',gripper=-1)
    parsed=worker_packet(raw,'local-capture-input.v2')
    for _ in range(6):
        before=capture.position.copy()
        rows,targets,error=capture.plan_packet(parsed)
        assert len(rows)==15 and error==0
        np.testing.assert_array_equal(capture.position,before)  # Planning has no execution side effects.
        for position,velocity,grips,_ in rows:
            np.testing.assert_array_equal(position[[1,4,5]],before[[1,4,5]])
            assert np.max(np.abs(velocity[[2,3]])) <= .200001
        capture.position,capture.targets,capture.grippers=rows[-1][0],targets,rows[-1][2]
    np.testing.assert_allclose(capture.position[2:4],[-.01,-.01],atol=1e-8)
    assert calls==[[1,0]]*90
