from pathlib import Path
import json,yaml
from pydantic import TypeAdapter
from embodied_contracts import models as m
from embodied_mock.control import create_app
from embodied_mock.fixtures import seed,canonical
ROOT=Path(__file__).resolve().parents[1]
app=create_app();spec=app.openapi()
# Keep authenticated APIs only; dev storage handlers are excluded at declaration.
spec['servers']=[{'url':'http://127.0.0.1:8080','description':'development mock; production uses HTTPS'}]
spec['components']['securitySchemes']={'BearerAuth':{'type':'http','scheme':'bearer'}}
spec['security']=[{'BearerAuth':[]}]
(ROOT.parents[1]/'contracts/control-plane.openapi.yaml').write_text(yaml.safe_dump(spec,allow_unicode=True,sort_keys=False),encoding='utf-8')
for name in ['GeneratorInstallation','GeneratorBuildManifest','PolicyRuntimeRelease','EvaluationExecutionProfile','RemotePolicyBinding','PolicyWorkerSpec','PolicyResultIdentity','RunSpec','CaseManifest','EpisodeResult','DatasetManifest','ModelCreate','IOProfile','TaskRelease','RuntimeBundleRelease','CompatibilityProfile','EvaluationProtocol','BenchmarkRelease','GenerationRecipe','PolicyAdapterRelease','ResourceProfile','EpisodeShardIndex','TrainingPreset','ArtifactJobSpec','ArtifactJobReport','TaskBackendBinding','PortableTaskDefinition','BackendMapping','ExecutionProvenance','GenerationCreate','SessionCreate']:
    schema=getattr(m,name).model_json_schema();schema['$schema']='https://json-schema.org/draft/2020-12/schema'
    (ROOT.parents[1]/'contracts/schemas'/f'{name}.schema.json').write_text(json.dumps(schema,ensure_ascii=False,indent=2)+'\n')
cat,blobs,model=seed()
(ROOT/'fixtures/catalog.json').write_bytes(canonical([x.model_dump(mode='json') for x in cat.values()]))
(ROOT/'examples/model.create.json').write_bytes(canonical(model))
examples={'evaluation.create.json':m.EvalCreate(benchmark_release_id='benchmark_mock_v1',model_id='model_mock_v1'),'generation.script.json':m.GenerationCreate(generation_recipe_id='recipe_script_mock_v1',compatibility_profile_id='profile_mock_a_v1',target_accepted_episodes=2,max_candidates=4,max_wall_seconds=120,sampler_seed=0),'session.create.json':m.SessionCreate(compatibility_profile_id='profile_mock_a_v1',num_envs=2,preferred_envs_per_shard=2,training_preset_id='training_mock_v1')}
for name,value in examples.items():(ROOT/'examples'/name).write_bytes(canonical(value))
for name,(ref,blob) in blobs.items():
    (ROOT/'fixtures'/f'{name}.json').write_bytes(blob)
print('Exported',len(spec['paths']),'HTTP paths and',len(list((ROOT.parents[1]/'contracts/schemas').glob('*.json'))),'schemas')

# Generate schema-specific field guide; do not maintain a second manual field list.
rows=['# HTTP 与 manifest 字段索引｜0.6.1','', '由 tools/export_contracts.py 生成。复杂语义见主文档与 portability_spec.md。','']
for name,schema in sorted(spec['components']['schemas'].items()):
    rows += ['## '+name,'','| 字段 | 必填 | 类型／引用 |','|---|---|---|']
    for field,p in schema.get('properties',{}).items():
        typ=p.get('type') or p.get('$ref') or json.dumps(p.get('anyOf',p.get('oneOf',[])),ensure_ascii=False)
        rows.append('| '+field+' | '+('是' if field in schema.get('required',[]) else '否')+' | '+str(typ).replace('|',' / ')+' |')
    rows.append('')
(ROOT/'docs/http_fields.md').write_text('\n'.join(rows)+'\n')
