"""Finite source ownership and physically faithful native-drive replay admission."""
import copy
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.robotwin_native_ports.source import JOINTS, REVISION, selected_episode, source_reasons


def source_fixture():
    t = 2
    order = ['entity0:'+name for name in JOINTS]
    recipe = dict(id='robotwin-test-port',task_id='stack_blocks_two',benchmark_id='robotwin',backend_id='mujoco',
                  provider='robotwin_native_port_mujoco',robot_id='aloha-agilex',control_mode='native_dense_joint_position_velocity',
                  method='SOURCE_REPLAY',source_kind='dataset',source_transfer_policy='REGISTERED_NATIVE_PORT',
                  available=True,execution={'python':sys.executable})
    profile = dict(benchmark_id='robotwin',backend_id='sapien',robot_id='aloha-agilex',
                   control_mode=recipe['control_mode'],joint_order=order,physics_frequency_hz=250,
                   native_drive_properties=[dict(joint=name,stiffness=1000,damping=200,mode='force',
                                                 force_limit=float(np.finfo(np.float32).max)) for name in order],
                   semantic_actors={'block1':0,'block2':1},command_fields={
                       key:{'joint_order':order,'chunk_shape':[15,38]}
                       for key in ('joint_drive_position','joint_drive_velocity','feedforward_force')})
    for key,(angular,linear) in {'joint_drive_position':('rad','m'),'joint_drive_velocity':('rad/s','m/s'),
                                'feedforward_force':('N*m','N')}.items():
        profile['command_fields'][key].update(units=[angular]*34+[linear]*4,
                mode='native_feedforward_force' if key=='feedforward_force' else 'absolute_native_drive_target')
    metadata = dict(T=t,task_id=recipe['task_id'],profile=profile,quality={'native_success':True,'accepted':True},
                    provenance={'provider':'robotwin_native_augmentation','sampling_preset':'clean','source':{'revision':REVISION}},
                    source_family_id='family-native-source',split='TRAIN')
    pose=np.zeros((3,2,7),np.float32);pose[...,3]=1
    base=np.zeros((3,1,7),np.float32);base[...,3]=1
    mask=np.ones((t,15),bool);mask[-1,3:]=False
    arrays={'obs__joint_position':np.zeros((3,38),np.float32),'obs__joint_velocity':np.zeros((3,38),np.float32),
            'state__object_pose_world_wxyz':pose,'state__robot_base_pose_wxyz':base,
            'state__object_velocity_world':np.zeros((3,2,6),np.float32),'command__valid_substeps':mask,
            'command__gripper_normalized':np.full((t,15,2),.01/.055,np.float32),
            'rewards':np.zeros(t,np.float32),'terminated':np.array([False,True]),'truncated':np.zeros(t,bool),
            'sim_time_ns':np.array([0,60_000_000,72_000_000],np.int64)}
    arrays.update({'command__'+key:np.zeros((t,15,38),np.float32)
                   for key in ('joint_drive_position','joint_drive_velocity','feedforward_force')})
    return recipe,metadata,arrays


def test_native_dataset_replay_requires_complete_velocity_and_semantic_binding():
    recipe,meta,arrays=source_fixture()
    assert source_reasons(recipe,meta,arrays)==[]
    changed=copy.deepcopy(meta);changed['profile']['joint_order'].reverse()
    assert any('38 关节' in r for r in source_reasons(recipe,changed,arrays))
    changed=copy.deepcopy(meta);changed['provenance']['provider']='robotwin_expert'
    assert source_reasons(recipe,changed,arrays)  # Older expert schema cannot reconstruct object velocity.
    changed=copy.deepcopy(meta);changed['profile']['semantic_actors']={'block1':1,'block2':0}
    assert source_reasons(recipe,changed,arrays)
    del arrays['state__object_velocity_world']
    assert any('object_velocity' in r for r in source_reasons(recipe,meta,arrays))


@pytest.mark.parametrize('change',['stiffness','force_limit','mode','units'])
def test_changed_native_controller_semantics_cannot_reuse_the_adapter(change):
    recipe,meta,arrays=source_fixture()
    if change=='units':meta['profile']['command_fields']['joint_drive_position']['units'][0]='degrees'
    else:meta['profile']['native_drive_properties'][0][change]=100 if change!='mode' else 'acceleration'
    assert source_reasons(recipe,meta,arrays)


@pytest.mark.parametrize('mutation',['mask','time','gripper','quaternion','moving_base'])
def test_native_replay_rejects_inconsistent_source_physics(mutation):
    recipe,meta,a=source_fixture()
    if mutation=='mask':a['command__valid_substeps'][0,5]=False
    elif mutation=='time':a['sim_time_ns'][-1]+=100
    elif mutation=='gripper':a['command__gripper_normalized'][0,0,0]=1
    elif mutation=='quaternion':a['state__object_pose_world_wxyz'][0,0,3]=.5
    elif mutation=='moving_base':a['state__robot_base_pose_wxyz'][1,0,0]=.1
    assert source_reasons(recipe,meta,a)


def test_finite_selection_is_seeded_without_reusing_rejected_sources():
    spec={'source':{'manifest':{'episodes':['a','b','c']}},'request':{'seed':2,'max_candidates':3}}
    assert [selected_episode(spec,i) for i in range(3)]==['c','a','b']
    with pytest.raises(ValueError,match='repeat'):selected_episode(spec,3)
    spec['request']['max_candidates']=4
    with pytest.raises(ValueError,match='repeat'):selected_episode(spec,0)


@pytest.mark.parametrize('verified,budget,split,expected',[(True,1,'TRAIN','READY'),(False,1,'TRAIN','BLOCKED'),
                                                         (True,2,'TRAIN','BLOCKED'),(True,1,'DEV','BLOCKED')])
@pytest.mark.parametrize('backend',['mujoco','isaacsim'])
def test_service_admits_only_verified_finite_same_split_source(tmp_path,verified,budget,split,expected,backend):
    from local_platform.generation.dataset import write_episode,publish_dataset
    from local_platform.generation.service import GenerationService
    recipe,meta,arrays=source_fixture()
    recipe.update(backend_id=backend,provider='robotwin_native_port_'+backend)
    path=write_episode(tmp_path/'source','episode',arrays,meta)
    service=GenerationService(SimpleNamespace(directory=tmp_path/'data',compute_lock=threading.Lock()),lambda:[recipe])
    publish_dataset(tmp_path/'source',service.datasets,{'id':'source-dataset','task_id':recipe['task_id'],
                    'status':'READY','native_success_verified':verified},[path])
    plan=service.create_plan({'recipe_id':recipe['id'],'source_dataset_id':'source-dataset',
                             'max_candidates':budget,'split':split})
    assert plan['status']==expected,plan['reasons']
    assert plan['source']['manifest']['episodes'][0]['source_family_id']=='family-native-source'
    assert not service.list_jobs()['items']


@pytest.mark.parametrize('backend',['unknown','mujoco'])
def test_isaac_provider_cannot_claim_an_unregistered_engine(tmp_path,backend):
    from local_platform.generation.dataset import write_episode,publish_dataset
    from local_platform.generation.service import GenerationService
    recipe,meta,arrays=source_fixture()
    recipe.update(backend_id=backend,provider='robotwin_native_port_isaacsim')
    path=write_episode(tmp_path/'source','episode',arrays,meta)
    service=GenerationService(SimpleNamespace(directory=tmp_path/'data',compute_lock=threading.Lock()),lambda:[recipe])
    publish_dataset(tmp_path/'source',service.datasets,{'id':'source-dataset','task_id':recipe['task_id'],
                    'status':'READY','native_success_verified':True},[path])
    plan=service.create_plan({'recipe_id':recipe['id'],'source_dataset_id':'source-dataset','max_candidates':1})
    assert plan['status']=='BLOCKED'
    assert any('跨引擎语义适配器' in reason for reason in plan['reasons'])


@pytest.mark.parametrize('field',['source_dataset_id','source_dataset_sha256','source_candidate_id',
                                  'source_family_id','source_split'])
def test_isaac_publication_rechecks_every_frozen_source_field(tmp_path,monkeypatch,field):
    from local_platform.generation.dataset import write_episode,publish_dataset,read_episode
    from local_platform.generation.native_augmentation import lineage
    from local_platform.generation.service import GenerationService
    recipe,meta,arrays=source_fixture()
    recipe.update(backend_id='isaacsim',provider='robotwin_native_port_isaacsim')
    path=write_episode(tmp_path/'source','episode',arrays,meta)
    service=GenerationService(SimpleNamespace(directory=tmp_path/'data',compute_lock=threading.Lock()),lambda:[recipe])
    publish_dataset(tmp_path/'source',service.datasets,{'id':'source-dataset','task_id':recipe['task_id'],
                    'status':'READY','native_success_verified':True},[path])
    plan=service.create_plan({'recipe_id':recipe['id'],'source_dataset_id':'source-dataset','max_candidates':1})
    assert plan['status']=='READY'
    original,_=read_episode(tmp_path/'source',path)
    meta['provenance']=lineage(plan,original)
    meta['provenance'][field]='forged'
    output=service._job_dir('gen-fixture')
    candidate=write_episode(output,'candidate-000000',arrays,meta)
    monkeypatch.setattr(service,'_candidates',lambda _: [dict(status='accepted',candidate_id='candidate-000000',
                                                           index=0,episode_path=candidate)])
    with pytest.raises(ValueError,match='source identity differs'):
        service._publish_job('gen-fixture',plan)
    assert not (service.datasets/'dataset-gen-fixture').exists()


def test_missing_dataset_cannot_be_reinterpreted_as_official_archive(tmp_path):
    from local_platform.generation.service import GenerationService
    recipe,_,_=source_fixture()
    service=GenerationService(SimpleNamespace(directory=tmp_path,compute_lock=threading.Lock()),lambda:[recipe])
    plan=service.create_plan({'recipe_id':recipe['id'],'max_candidates':1})
    assert plan['status']=='BLOCKED'
    assert any('已发布源数据集' in r for r in plan['reasons'])


def test_real_original_asset_loader_preserves_all_native_drives_and_uv():
    import json
    from pathlib import Path
    from local_platform.generation.robotwin_native_ports.assets import read_manifest
    directory=Path(__file__).resolve().parents[1]/'.runtimes/assets/generation-native-ports/robotwin-aloha-stack-v6'
    if not directory.exists():pytest.skip('Original RoboTwin snapshot not installed')
    manifest,physics,_=read_manifest(directory)
    assert physics['active_joint_order']==JOINTS
    unique={v['mesh']:v for v in manifest['robot_visuals']}
    missing=[v for v in unique.values() if v['missing_source_uv']]
    assert len(missing)==12
    assert all(v['texture'] is None and v['source_image'] and v['applied_material']=='baseColor_only' for v in missing)
    textured=[v for v in unique.values() if v['texture']]
    assert textured and all(v['uv_count']>0 for v in textured)
    assert all(v['stiffness']==1000 and v['damping']==200 for v in physics['drive_properties'].values())
