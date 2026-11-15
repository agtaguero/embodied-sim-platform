#!/usr/bin/env python3
"""Audit SO100 native recorded actions, states, asset bytes and original success."""
import argparse,json,hashlib
from pathlib import Path
import numpy as np
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from local_platform.data_assets.dataset import read_manifest, iter_episodes
p=argparse.ArgumentParser();p.add_argument('report',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();assert not a.output.exists()
r=json.loads(a.report.read_text());assert r['status']=='passed'
directory=Path(r['data_directory'])/'datasets'/r['dataset_id'];manifest=read_manifest(directory);assert manifest['sha256']==r['dataset_sha256']
assets=r['execution']['so100_native_assets'];package=Path(assets['package_root'])
for name,v in assets['files'].items():
 path=package/name;assert path.is_file() and path.stat().st_size==v['size_bytes'];assert hashlib.sha256(path.read_bytes()).hexdigest()==v['sha256'],name
limits=np.asarray(assets['joint_limits_rad']);rows=[];seeds=set();families=set();commands=0;rgb_count=0
for m,z in iter_episodes(directory,manifest):
 T=m['T'];profile=m['profile'];assert profile['robot_id']=='so100' and profile['control_mode']=='pd_joint_pos'
 assert profile['control_frequency_hz']==20 and profile['physics_frequency_hz']==100
 assert profile['command_fields']['environment_action']['joint_order']==assets['joint_order']
 assert profile['command_fields']['environment_action']['units']==['rad']*6
 cmd=z['command__environment_action'];q=z['obs__qpos'];dq=z['obs__qvel'];full=z['state__articulations_so100'];cube=z['state__actors_cube'];goal=z['state__actors_goal_site'];rgb=z['obs__rgb_base_camera']
 assert cmd.shape==(T,6) and q.shape==dq.shape==(T+1,6) and full.shape==(T+1,25)
 assert np.all(cmd>=limits[:,0]-1e-5) and np.all(cmd<=limits[:,1]+1e-5)
 np.testing.assert_array_equal(q,full[:,13:19]);np.testing.assert_array_equal(dq,full[:,19:25])
 np.testing.assert_array_equal(z['sim_time_ns'],np.arange(T+1)*50_000_000)
 assert rgb.shape==(T+1,128,128,3) and rgb.dtype==np.uint8 and rgb.std()>1
 assert not np.array_equal(rgb[0],rgb[-1])
 np.testing.assert_array_equal(goal,np.repeat(goal[:1],T+1,axis=0))
 distance=np.linalg.norm(cube[:,:3]-goal[:,:3],axis=1);velocity=np.max(abs(dq[:,:5]),axis=1)
 success=(distance<=.0125*1.25)&(velocity<=.2)
 assert not success[:-1].any() and bool(success[-1]),(m['candidate_id'],distance[-1],velocity[-1])
 assert not z['truncated'].any() and not z['terminated'][:-1].any() and z['terminated'][-1]
 assert m['quality']['native_success'] and m['quality']['complete_episode'] and not m['quality']['initial_state_success']
 assert np.isfinite(cmd).all() and np.isfinite(z['rewards']).all() and len(z['rewards'])==T
 seed=m['provenance']['seed'];assert seed not in seeds;seeds.add(seed);assert m['source_family_id'] not in families;families.add(m['source_family_id'])
 rows.append({'candidate_id':m['candidate_id'],'episode_sha256':m['sha256'],'seed':seed,'commands':T,'rgb_frames':T+1,'final_object_goal_distance_m':float(distance[-1]),'final_max_abs_arm_qvel_rad_s':float(velocity[-1]),'native_goal_threshold_m':.015625,'initial_success':False,'first_success_at_terminal':True})
 commands+=T;rgb_count+=T+1
assert len(rows)==r['accepted_episodes'] and commands==r['commands']
source_files=['envs/tasks/tabletop/pick_cube.py','envs/tasks/tabletop/pick_cube_cfgs.py','agents/robots/so100/so_100.py']
out={'schema_version':'so100-independent-native-readback.v1','status':'passed','scope':'Independent original native predicate recomputation from recorded object/goal/qvel; full arrays/hash and current asset-byte readback. No simulator/GPU execution.','recipe_sha256':r['identity_sha256'],'provider_sha256':r['execution']['code_sha256'],'worker_sha256':r['worker_code_sha256'],'report_sha256':hashlib.sha256(a.report.read_bytes()).hexdigest(),'dataset_sha256':manifest['sha256'],'episodes':rows,'accepted_episodes':len(rows),'commands':commands,'rgb_frames':rgb_count,'asset_files_verified':len(assets['files']),'source_predicate_sha256':{f:hashlib.sha256((package/f).read_bytes()).hexdigest() for f in source_files},'limits':['Native environment source owns five 100Hz physics steps per 20Hz command; audit checks recorded control timestamps, not an independent physics clock.','Official mplib runtime exposes no global seed hook in this build; environment/Python/NumPy/Torch seeds recorded, planner determinism not claimed.']}
a.output.write_text(json.dumps(out,indent=2)+'\n');print({k:out[k] for k in ['status','accepted_episodes','commands','rgb_frames','asset_files_verified']})
