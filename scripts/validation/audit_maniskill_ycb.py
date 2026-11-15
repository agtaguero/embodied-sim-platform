#!/usr/bin/env python3
"""Audit native YCB object accounting, actions, states and original success."""
import argparse,json,hashlib,collections,xml.etree.ElementTree as ET
from pathlib import Path
import numpy as np
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from local_platform.data_assets.dataset import read_manifest, iter_episodes
p=argparse.ArgumentParser();p.add_argument('report',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();assert not a.output.exists()
r=json.loads(a.report.read_text());assert r['status']=='passed';data=Path(r['data_directory']);directory=data/'datasets'/r['dataset_id'];manifest=read_manifest(directory);assert manifest['sha256']==r['dataset_sha256']
assets=r['execution']['ycb_native_assets'];package=Path(assets['package_root']);files=0
for tree in assets['trees'].values():
 for name,v in tree['files'].items():
  path=Path(tree['root'])/name;assert path.stat().st_size==v['size_bytes'] and hashlib.sha256(path.read_bytes()).hexdigest()==v['sha256'];files+=1
robot=ET.parse(assets['urdf']).getroot();joints={j.attrib['name']:j for j in robot.findall('joint')};names=[f'panda_joint{i}' for i in range(1,8)];limits=np.asarray([[float(joints[n].find('limit').attrib[k]) for k in ['lower','upper']] for n in names]);selections={}
for line in (data/'generation/outputs'/r['generation_id']/'logs.jsonl').read_text().splitlines():
 try:e=json.loads(json.loads(line)['message'])
 except (ValueError,KeyError,TypeError):continue
 if isinstance(e,dict) and e.get('type')=='native_object_selection':
  assert e['candidate_id'] not in selections;selections[e['candidate_id']]=e
assert len(selections)==r['attempted_candidates']
rows=[];seeds=set();families=set();commands=0;rgb_count=0;counts=collections.Counter()
for m,z in iter_episodes(directory,manifest):
 T=m['T'];profile=m['profile'];assert profile['robot_id']=='panda_wristcam' and profile['control_mode']=='pd_joint_pos';assert profile['control_frequency_hz']==20 and profile['physics_frequency_hz']==100
 cmd=z['command__environment_action'];q=z['obs__qpos'];dq=z['obs__qvel'];full=z['state__articulations_panda_wristcam'];obj=z['state__object_pose_world_wxyz'];goal=z['state__goal_pose_world_wxyz']
 assert cmd.shape==(T,8) and q.shape==dq.shape==(T+1,9) and full.shape==(T+1,31)
 assert np.all(cmd[:,:7]>=limits[:,0]-1e-5) and np.all(cmd[:,:7]<=limits[:,1]+1e-5) and np.all(abs(cmd[:,7])<=1)
 np.testing.assert_array_equal(q,full[:,13:22]);np.testing.assert_array_equal(dq,full[:,22:31]);np.testing.assert_array_equal(obj,z['state__actors_ycb_object'][:,:7]);np.testing.assert_array_equal(goal,z['state__actors_goal_site'][:,:7])
 np.testing.assert_array_equal(z['sim_time_ns'],np.arange(T+1)*50_000_000);np.testing.assert_array_equal(goal,np.repeat(goal[:1],T+1,axis=0))
 for key in ['obs__rgb_base_camera','obs__rgb_hand_camera']:
  rgb=z[key];assert rgb.shape==(T+1,128,128,3) and rgb.dtype==np.uint8 and rgb.std()>1 and not np.array_equal(rgb[0],rgb[-1]);rgb_count+=T+1
 distance=np.linalg.norm(obj[:,:3]-goal[:,:3],axis=1);velocity=np.max(abs(dq[:,:7]),axis=1);success=(distance<=.025)&(velocity<=.2)
 assert not success[:-1].any() and success[-1];assert not z['truncated'].any() and not z['terminated'][:-1].any() and z['terminated'][-1]
 assert m['quality']['native_success'] and m['quality']['complete_episode'] and not m['quality']['initial_state_success'];assert np.isfinite(cmd).all() and np.isfinite(z['rewards']).all()
 seed=m['provenance']['seed'];assert seed not in seeds;seeds.add(seed);assert m['source_family_id'] not in families;families.add(m['source_family_id'])
 selected=m['provenance']['selected_object'];event=selections[m['candidate_id']];assert event['object_name']==selected and event['seed']==seed;counts[selected]+=1
 rows.append({'candidate_id':m['candidate_id'],'episode_sha256':m['sha256'],'seed':seed,'object_name':selected,'commands':T,'final_object_goal_distance_m':float(distance[-1]),'final_max_arm_velocity_rad_s':float(velocity[-1]),'initial_success':False,'first_success_at_terminal':True});commands+=T
assert len(rows)==r['accepted_episodes'] and commands==r['commands']
rejected=[{**c,'object_name':selections[c['candidate_id']]['object_name']} for c in r['candidate_results'] if c['status']!='accepted']
out={'schema_version':'ycb-independent-native-readback.v1','status':'passed','scope':'Independent unchanged native predicate recomputation from recorded object/goal/arm velocity, byte/hash readback and complete per-candidate sampled-model accounting; no simulation/GPU','recipe_sha256':r['identity_sha256'],'worker_sha256':r['worker_code_sha256'],'report_sha256':hashlib.sha256(a.report.read_bytes()).hexdigest(),'dataset_sha256':manifest['sha256'],'accepted_episodes':len(rows),'commands':commands,'rgb_observations':rgb_count,'asset_files_verified':files,'accepted_object_counts':dict(counts),'rejected_candidates_with_objects':rejected,'episodes':rows,'limits':['Top-down width/grasp/planning rejection can bias the accepted model distribution; this is not proof of all YCB objects or an official task expert.','20Hz recorded control timestamps audited; no independent physics clock rerun.','mplib has no global seed hook in this runtime; native environment/Python/NumPy/Torch seeded, planner determinism not claimed.']};a.output.write_text(json.dumps(out,indent=2)+'\n');print({k:out[k] for k in ['status','accepted_episodes','commands','rgb_observations','asset_files_verified','accepted_object_counts']})
