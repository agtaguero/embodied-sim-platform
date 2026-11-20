#!/usr/bin/env python3
"""Automated external-input protocol validation, never physical-device evidence.

This local validator admits a dependency-checked recipe solely in its isolated
service instance. Production HTTP has no gate override. Successful reports are
independently audited before a matching capture capability gate is added.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np

from local_platform.generation.capture import CaptureService, mount_capture_api
from local_platform.generation.capture_admission import _local_declarations, selected_catalog
from local_platform.generation.catalog import get_catalog
from local_platform.data_assets.dataset import atomic_json, iter_episodes
from local_platform.generation_control.service import GenerationService, now
from local_platform.generation.worker import code_identity
from scripts.validation.validate_generation_capability import ValidationManager


def task_catalog(task):
    recipe = next(item for item in _local_declarations() if item['task_id'] == task)
    return selected_catalog(recipe['id'], {})


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--data-dir',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--task',choices=['PushCube-v1','PickCube-v1','stack_blocks_two'],required=True)
    parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--mode',choices=['smoke','complete'],default='smoke')
    args=parser.parse_args()
    if args.data_dir.exists() or args.report.exists():
        raise ValueError('Validation requires fresh isolated data/report paths')
    args.data_dir.mkdir(parents=True)
    manager=ValidationManager(args.data_dir)
    generation=GenerationService(manager,lambda:get_catalog({}))
    def catalog():
        items=task_catalog(args.task)['items']
        return {'items':[dict(item,available=True) if item['task_id']==args.task and item['dependencies_available'] else item for item in items]}
    capture=CaptureService(manager,generation,catalog=catalog)
    app=FastAPI();mount_capture_api(app,capture)
    recipe=next(r for r in catalog()['items'] if r['task_id']==args.task)
    report={'validation_kind':'automated_external_input_native_capture','created_at':now(),'hardware_validated':[],
            'recipe_id':recipe['id'],'identity_sha256':recipe['identity_sha256'],
            'capture_code_sha256':recipe['execution']['code_sha256'],'worker_code_sha256':code_identity(),
            'validation_policy_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'seed':args.seed,'mode':args.mode,'passed':False,'accepted_episodes':0}
    session=None
    try:
        manager.compute_lock.start()
        capture.start()
        assert recipe['dependencies_available'],recipe['reason']
        with TestClient(app) as client:
            result=client.post('/api/capture-sessions',json={'recipe_id':recipe['id'],'device':'external','seed':args.seed,
                               'max_steps':1200,'max_wall_seconds':600,'max_bytes':128*1024**2})
            assert result.status_code==201,result.text
            session=result.json();headers={'X-Capture-Token':session['token']}
            route='/api/capture-sessions/'+session['id']
            arm='left' if args.task=='stack_blocks_two' else 'single'
            def send(velocity=(0,0,0),gripper=1,angular=(0,0,0),deadman=True):
                nonlocal session
                if session.get('episode_complete'):
                    if session.get('native_success'):return None
                    raise ValueError('Native environment ended before task success')
                packet={'protocol':'local-capture-input.v2','sequence':session['sequence']+1,'deadman':deadman,
                        'arm':arm,'frame':'world','velocity_m_s':list(velocity),'angular_velocity_rad_s':list(angular),'gripper':gripper}
                response=client.post(route+'/input',json=packet,headers=headers)
                assert response.status_code==200,response.text
                session=response.json()
                return packet
            initial=session['state']
            send(deadman=False)
            assert session['steps']==0
            p=send((.01,0,0))
            retried=client.post(route+'/input',json=p,headers=headers)
            assert retried.json()['steps']==1
            report['duplicate_input_did_not_repeat_physics']=True
            report['idle_input_did_not_advance_physics']=True
            if args.mode=='smoke':
                send((0,0,0),gripper=-1)
                if args.task=='stack_blocks_two':
                    arm='right';send((0,0,.01),gripper=-.5,angular=(0,0,.05))
                else:
                    bad=dict(p,sequence=session['sequence']+1,angular_velocity_rad_s=[0,0,.1])
                    assert client.post(route+'/input',json=bad,headers=headers).status_code==422
                    send((0,.01,0),gripper=1)
                report.update(steps=session['steps'],physics_steps=session['physics_steps'],initial_state=initial,final_state=session['state'])
                response=client.post(route+'/cancel',headers=headers)
                assert response.json()['status']=='cancelled'
                assert not manager.compute_lock.snapshot()["active_count"]
                report.update(passed=True,cancellation_releases_compute=True)
            else:
                def tcp():return np.asarray(session['state']['state__tcp_pose_world_wxyz'])[:3]
                def move(target,gripper=1,limit=250,tolerance=.003):
                    target=np.asarray(target)
                    for _ in range(limit):
                        if session.get('episode_complete') and session.get('native_success'):return
                        delta=target-tcp()
                        if np.linalg.norm(delta)<tolerance:return
                        velocity=np.clip(delta*6,-.08,.08)
                        velocity*=min(1,.12/max(np.linalg.norm(velocity),1e-10))
                        send(velocity,gripper)
                    raise ValueError('External waypoint did not converge: '+str((target,tcp())))
                if args.task=='stack_blocks_two':
                    objects=np.asarray(initial['state__object_pose_world_wxyz'])
                    home=np.asarray(initial['state__controller_tcp_target_world_wxyz'])
                    side=0
                    def pose():return np.asarray(session['state']['state__controller_tcp_target_world_wxyz'])[side]
                    def multiply(a,b):
                        return np.r_[a[0]*b[0]-np.dot(a[1:],b[1:]),a[0]*b[1:]+b[0]*a[1:]+np.cross(a[1:],b[1:])]
                    def angle_to(target,current):
                        q=multiply(target,np.r_[current[0],-current[1:]])
                        q/=np.linalg.norm(q)
                        if q[0]<0:q=-q
                        length=np.linalg.norm(q[1:])
                        return q[1:]*(2*np.arctan2(length,q[0])/length if length>1e-10 else 2)
                    # Hand-authored single-arm packets move the red block to a
                    # shared central workspace before stacking green. Crossing
                    # the whole table with one arm can exceed the native limits.
                    # No native planner, task expert or joint-state writes.
                    top=np.array([.5,-.5,.5,.5])
                    def move_rt(target,orientation,gripper=1,limit=250):
                        for _ in range(limit):
                            current=pose();delta=np.asarray(target)-current[:3]
                            angle=angle_to(orientation,current[3:])
                            if np.linalg.norm(delta)<.001 and np.linalg.norm(angle)<.008:return
                            velocity=np.clip(delta*4,-.08,.08)
                            velocity*=min(1,.12/max(np.linalg.norm(velocity),1e-10))
                            angular=np.clip(angle*4,-.4,.4)
                            angular*=min(1,.6/max(np.linalg.norm(angular),1e-10))
                            send(velocity,gripper,angular)
                        raise ValueError('External RoboTwin waypoint did not converge')
                    for object_index in (0,1):
                        objects=np.asarray(session['state']['state__object_pose_world_wxyz'])
                        obj=objects[object_index,:3]
                        arm='left' if obj[0]<0 else 'right'
                        side=0 if arm=='left' else 1
                        orientations=[multiply(multiply(objects[object_index,3:],np.array([np.cos(i*np.pi/4),0,0,np.sin(i*np.pi/4)])),top) for i in range(4)]
                        target_r=min(orientations,key=lambda r:np.linalg.norm(angle_to(r,pose()[3:])))
                        move_rt(obj+[0,0,.11],target_r)
                        move_rt(obj+[0,0,.002],target_r)
                        for _ in range(15):send(gripper=-1)
                        move_rt(obj+[0,0,.10],target_r,-1)
                        actual=np.asarray(session['state']['state__tcp_pose_world_wxyz'])[side,:3]
                        carried=np.asarray(session['state']['state__object_pose_world_wxyz'])[object_index,:3]
                        bias=actual-carried
                        destination=(np.array([0.,-.13,obj[2]+.003]) if object_index==0 else
                                     np.asarray(session['state']['state__object_pose_world_wxyz'])[0,:3]+[0,0,.053])
                        move_rt(destination+[0,0,.10]+bias,target_r,-1)
                        move_rt(destination+bias,target_r,-1)
                        for _ in range(15):send(gripper=1)
                        move_rt(destination+[0,0,.10]+bias,target_r,1)
                        if object_index==0:
                            move_rt(home[side,:3],home[side,3:],1)
                    for _ in range(15):send(gripper=1)
                else:
                    obj=np.asarray(initial['state__object_pose_world_wxyz'])[:3]
                    goal=np.asarray(initial['state__goal_pose_world_wxyz'])[:3]
                    if args.task=='PushCube-v1':
                        direction=goal[:2]-obj[:2];direction/=np.linalg.norm(direction)
                        behind=np.r_[obj[:2]-direction*.065,.12]
                        move(behind,-1);behind[2]=obj[2]+.005;move(behind,-1)
                        target=np.r_[goal[:2]-direction*.025,behind[2]]
                        move(target,-1,tolerance=.004)
                    else:
                        move(obj+[0,0,.15],1);move(obj+[0,0,.005],1)
                        for _ in range(25):send(gripper=-1)
                        move(goal,-1)
                    for _ in range(20):send(gripper=-1)
                response=client.post(route+'/finish',headers=headers)
                assert response.status_code==200,response.text
                result=response.json()
                assert result['status']=='saved',result
                metadata,arrays=next(iter_episodes(generation.dataset_directory(result['dataset_id'])))
                t=metadata['T']
                assert arrays['command__device_sequence'].shape==(t,)
                assert all(len(value)==t+1 for key,value in arrays.items() if key.startswith(('obs__','state__')))
                assert metadata['provenance']['task_expert_executed'] is False
                assert metadata['provenance']['method']=='EXTERNAL_DEVICE_INPUT'
                assert metadata['quality']['native_success'] and metadata['quality']['reset_count']==1
                report.update(passed=True,accepted_episodes=1,dataset_id=result['dataset_id'],transitions=t,
                              quality=metadata['quality'],provenance=metadata['provenance'])
    except BaseException as exc:
        report.update(error_type=type(exc).__name__,error=str(exc)[:2000])
        if session:
            report['last_view']={k:v for k,v in session.items() if k not in {'frame_jpeg','token'}}
        raise
    finally:
        try:
            capture.close()
            manager.compute_lock.close()
        finally:
            atomic_json(args.report,report)
    print(str(args.report),flush=True)


if __name__=='__main__':main()
