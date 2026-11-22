#!/usr/bin/env python3
"""Read-only, independent command/timing/lineage audit of captured datasets."""
import argparse
from pathlib import Path
import numpy as np
from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_manifest


def matrix(q):
    w,x,y,z=q/np.linalg.norm(q)
    return np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                     [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                     [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]])


def audit(directory, *, expected_method='EXTERNAL_DEVICE_INPUT'):
    manifest=read_manifest(directory)
    assert manifest['quality_origin']=='native_teleoperation'
    assert manifest['native_success_verified'] is True
    result=[]
    for metadata,arrays in iter_episodes(directory):
        t=metadata['T'];profile=metadata['profile'];p=metadata['provenance']
        assert p['input_protocol']=='local-capture-input.v2' and p['reset_count']==1
        assert p['method']==expected_method and p['task_expert_executed'] is False
        assert metadata['quality']['accepted'] and metadata['quality']['native_success']
        assert metadata['source_family_id'] and metadata['split']==manifest['split']
        assert np.all(np.diff(arrays['command__device_sequence'])>0)
        assert all(len(value)==t+1 for key,value in arrays.items() if key.startswith(('obs__','state__')))
        assert all(len(value)==t for key,value in arrays.items() if key.startswith('command__'))
        cameras=[key for key in arrays if key.startswith('obs__rgb_')]
        assert cameras and all(arrays[key].dtype==np.uint8 and arrays[key].std()>1 for key in cameras)
        dt=1/profile['control_frequency_hz']
        np.testing.assert_allclose(np.diff(arrays['sim_time_ns']),dt*1e9,atol=2,rtol=0)
        velocity=arrays['command__device_velocity_world_m_s']
        angular=arrays['command__device_angular_velocity_world_rad_s']
        assert np.max(np.abs(velocity))<=.100001 and np.max(np.linalg.norm(velocity,axis=1))<=.150001
        assert np.max(np.abs(angular))<=.500001 and np.max(np.linalg.norm(angular,axis=1))<=.750001
        if profile['benchmark_id']=='maniskill':
            assert np.all(arrays['command__device_arm']==0) and np.all(angular==0)
            roots=arrays['state__controller_root_pose_world_wxyz'][:-1,3:]
            transformed=np.stack([matrix(q).T@v for q,v in zip(roots,velocity)])
            expected=np.c_[transformed*dt/.1,arrays['command__device_gripper_normalized']]
            np.testing.assert_allclose(arrays['command__environment_action'],expected,atol=2e-6,rtol=0)
            assert arrays['command__arm_joint_position_target'].shape==(t,7)
        else:
            assert profile['benchmark_id']=='robotwin'
            for key in ('command__ee_target_world_wxyz', 'state__controller_tcp_target_world_wxyz'):
                # Inspect raw components before any rotation utility can hide
                # a non-unit input by silently normalizing its quaternion.
                norms=np.linalg.norm(arrays[key][...,3:].astype(float),axis=-1)
                np.testing.assert_allclose(norms,1,atol=2e-7,rtol=0)
            mask=arrays['command__valid_substeps']
            assert mask.shape==(t,15) and mask.all()
            for key in ('joint_drive_position','joint_drive_velocity','feedforward_force'):
                assert arrays['command__'+key].shape==(t,15,38)
            order=profile['joint_order']
            commands=arrays['command__joint_drive_position']
            limits=np.asarray([[(-np.inf if index==0 else np.inf) if value is None else value
                                for index,value in enumerate(row)] for row in profile['drive_target_limits']],float)
            assert limits.shape==(38,2)
            assert not np.isnan(limits).any() and np.all(limits[:,0]<=limits[:,1])
            assert np.all(commands>=limits[None,None,:,0]-1e-5)
            assert np.all(commands<=limits[None,None,:,1]+1e-5)
            # Recompute finger requests from stored normalized commands and the
            # original native drive mapping. Negative targets are legitimate;
            # measured qpos is deliberately not substituted for drive requests.
            normalized=arrays['command__gripper_normalized']
            assert normalized.shape==(t,15,2)
            for side_index,side in enumerate(('left','right')):
                mapping=profile['gripper_mapping'][side]
                low,high=mapping['range']
                finger=low+normalized[:,:,side_index]*(high-low)
                for mimic in mapping['mimic']:
                    index=order.index('entity0:'+mimic['joint'])
                    expected=finger*mimic['multiplier']+mimic['offset']
                    np.testing.assert_allclose(commands[:,:,index],expected,atol=1e-6,rtol=0)
            previous=arrays['state__drive_position'][:-1]
            for i,arm in enumerate(arrays['command__device_arm']):
                assert arm in (1,2)
                prefix='entity0:fl_joint' if arm==1 else 'entity0:fr_joint'
                selected=[j for j,name in enumerate(order) if name.startswith(prefix)]
                inactive=np.array([j for j in range(38) if j not in selected])
                np.testing.assert_allclose(commands[i][:,inactive],np.broadcast_to(previous[i,inactive],(15,len(inactive))),atol=1e-6,rtol=0)
            # Kinematics.inverse returns the maximum of the native IK residual
            # (checked there at 2e-5) and the independent world TCP FK distance
            # (checked there at 3e-5). The stored combined metric uses the latter.
            assert np.max(arrays['command__ik_residual'])<=3.001e-5
            np.testing.assert_allclose(arrays['state__drive_position'][1:],commands[:,-1],atol=1e-6,rtol=0)
        result.append({'episode_sha256':metadata['sha256'],'transitions':t,'rgb_cameras':cameras,
                       'reset_count':1,'source_family_id':metadata['source_family_id'],'passed':True})
    assert result and len(result)==manifest['accepted_episodes']
    return {'passed':True,'dataset_id':manifest['id'],'dataset_sha256':manifest['sha256'],'episodes':result,
            'scope':'stored native capture command/timing/lineage audit; native success is recorded runtime evidence, not recomputed physics',
            'hardware_validated':[]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dataset', required=True, type=Path)
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--method', choices=['EXTERNAL_DEVICE_INPUT', 'HUMAN_TELEOPERATION'], default='EXTERNAL_DEVICE_INPUT')
    args=parser.parse_args()
    if args.report.exists():raise ValueError('Audit report already exists')
    result = audit(args.dataset, expected_method=args.method)
    atomic_json(args.report, result)
    print(result)
if __name__=='__main__':main()
