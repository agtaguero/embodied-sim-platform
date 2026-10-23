"""MOCK inventories only; no executable robot wheel is included."""
from pathlib import Path
from embodied_mock.fixtures import seed,canonical
from embodied_contracts.models import RuntimeBundleRelease
from embodied_contracts.generator_packages import manifest_from_runtime,validate_catalog_inventory
r=Path(__file__).resolve().parents[1];out=r/'examples/generator_packaging';out.mkdir(exist_ok=True)
c,_,_=seed();a=c['runtime_portable_mock_a_v1'];b=c['runtime_portable_mock_b_v1'];e=c['runtime_mock_v1'].model_dump(mode='json')
e.update(release_id='runtime_eval_only_mock_v1',supported_modes=['EVALUATION','SESSION'],generator_ids=[],generator_installations=[],dependency_lock_ref=None,image_ref='example.invalid/eval-only@sha256:'+'c'*64)
e=RuntimeBundleRelease.model_validate(e);validate_catalog_inventory([e,a,b])
for name,x in [('evaluation_only',e),('generation_a',a),('generation_b',b)]:
 (out/(name+'.runtime.MOCK.json')).write_bytes(canonical(x));(out/(name+'.build_manifest.MOCK.json')).write_bytes(canonical(manifest_from_runtime(x)))
(out/'recipe.MOCK.json').write_bytes(canonical(c['recipe_portable_script_mock_v1']))
(out/'README.md').write_text('MOCK清单：纯评测无插件；两生成运行时引用同一逻辑生成release。wheel/lock摘要为占位，不含可用于真实任务的wheel，不可直接构建/部署。\n')
