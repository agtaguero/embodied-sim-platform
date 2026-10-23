"""Reproducible examples: executable CPU admission mocks + three DRAFT engine designs."""
from pathlib import Path
import json,copy
from fastapi.testclient import TestClient
from embodied_mock.control import create_app
from embodied_mock.fixtures import canonical,seed
from embodied_contracts.models import *
ROOT=Path(__file__).resolve().parents[1]
out=ROOT/'examples/portability';out.mkdir(exist_ok=True)
app=create_app();client=TestClient(app);client.headers['Authorization']='Bearer dev:project_a:developer'
def save(path,value):path.write_bytes(canonical(value))
for letter in ('a','b'):
    body=GenerationCreate(generation_recipe_id='recipe_portable_script_mock_v1',compatibility_profile_id='profile_portable_mock_'+letter+'_v1',target_accepted_episodes=2,max_candidates=10,max_wall_seconds=120,sampler_seed=7)
    response=client.post('/v1/projects/project_a/generations',json=body.model_dump(mode='json'),headers={'Idempotency-Key':'example-'+letter})
    response.raise_for_status();spec=app.state.store.attempts[response.json()['attempt_ids'][0]]['spec']
    data=spec.model_dump(mode='json')
    # Replace ephemeral identifiers only; every exported spec is validated again.
    data.update(run_id='run_portable_mock_'+letter,shard_id='shard_portable_mock_'+letter,attempt_id='attempt_portable_mock_'+letter)
    spec=RunSpec.model_validate(data)
    save(out/('generation.mock_'+letter+'.json'),body)
    save(out/('runspec.mock_'+letter+'.json'),spec)
    session=SessionCreate(compatibility_profile_id=body.compatibility_profile_id,num_envs=2,preferred_envs_per_shard=2,training_preset_id='training_portable_mock_v1')
    save(out/('session.mock_'+letter+'.json'),session)
# Regenerate old reference EVALUATION spec from current 0.6 catalog.
e=client.post('/v1/projects/project_a/evaluations',json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'},headers={'Idempotency-Key':'example-eval'}).json()
x=app.state.store.attempts[e['attempt_ids'][0]]['spec'].model_dump(mode='json')
x.update(run_id='run_mock_v1',shard_id='shard_mock_v1',attempt_id='attempt_mock_v1')
x['policy']['policy_epoch']='policyepoch_mock_v1'
engine=RunSpec.model_validate(x)
save(ROOT/'examples/runspec.mock.json',engine)
old=app.state.store.attempts[e['attempt_ids'][0]]['policy_spec'].model_dump(mode='json')
old.update(run_id=engine.run_id,shard_id=engine.shard_id,attempt_id=engine.attempt_id)
old['binding']=engine.policy.model_dump(mode='json')
from embodied_mock.fixtures import digest
old['environment_run_spec_sha256']=digest(engine)
save(ROOT/'examples/policy_worker.mock.json',PolicyWorkerSpec.model_validate(old))
# Three real-backend DRAFT declarations. No real assets, engine commit or tested images supplied.
cat,_,_=seed()
base=RunSpec.model_validate_json((out/'runspec.mock_a.json').read_bytes())
drafts=[]
for i,(backend,name) in enumerate([('MUJOCO','mujoco'),('SAPIEN','sapien'),('ISAAC_SIM','isaacsim')]):
    data=base.model_dump(mode='json')
    for obj in ('task','runtime','compatibility','io','resources','recipe','task_backend_binding'):
        data[obj]['status']='DRAFT';data[obj]['is_mock']=False
    data['task']['release_id']='task_close_box_portable_draft_v1'
    data['task']['task_key']='platform.close_box';data['task']['title']='关闭盒盖：三后端适配模板，未实现'
    data['runtime'].update(release_id='runtime_portable_'+name+'_draft_v1',backend=backend,
        image_ref='registry.example/portable-'+name+'@sha256:'+str(i+1)*64,
        software_versions={'template_status':'UNVERIFIED_NOT_DEPLOYABLE'})
    profile='profile_close_box_'+name+'_draft_v1';binding='binding_close_box_'+name+'_draft_v1'
    data['compatibility'].update(release_id=profile,task_release_id=data['task']['release_id'],runtime_bundle_release_id=data['runtime']['release_id'],task_backend_binding_id=binding)
    data['task_backend_binding'].update(release_id=binding,task_release_id=data['task']['release_id'],runtime_bundle_release_id=data['runtime']['release_id'],backend=backend)
    data['recipe'].update(release_id='recipe_close_box_script_draft_v1',task_release_id=data['task']['release_id'],compatibility_profile_ids=[profile])
    data['generation'].update(generation_recipe_id=data['recipe']['release_id'],compatibility_profile_id=profile)
    data.update(run_id='run_'+name+'_draft',attempt_id='attempt_'+name+'_draft',shard_id='shard_'+name+'_draft')
    validated=RunSpec.model_validate(data);save(out/('runspec.'+name+'.DRAFT.json'),validated);drafts.append(validated)
# A single semantic task definition appears identically in all three draft bindings.
assert len({d.task.model_dump_json() for d in drafts})==1
(out/'README.md').write_text('''# 可移植任务示例\n\n`mock_a` / `mock_b` 是两个不同绑定的 CPU 数值替身；backend 均为 MOCK。\n三个 `*.DRAFT.json` 仅演示同一 TaskRelease 如何绑定 MUJOCO / SAPIEN / ISAAC_SIM，均未接入真实引擎。\nDRAFT 的镜像 digest、资产引用与配置是结构占位；禁止直接部署，render_worker 会拒绝非发布配置。\n生产必须由 ENG 替换为实际资产、控制/相机/物理参数、依赖锁和验证证据，再生成新的发布 ID。\n每一份请求只含一个 compatibility_profile_id；更换引擎需要新建作业或新建会话。\n原生评测继续使用 examples/evaluation.create.json，不经过可移植 TaskBackendBinding。\n''')
print('Exported portable examples: two MOCK bindings and three non-runnable DRAFT templates')
