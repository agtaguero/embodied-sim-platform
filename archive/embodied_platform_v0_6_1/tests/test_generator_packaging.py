"""Packaging/admission CPU conformance; not real simulator or image tests."""
from pathlib import Path
from types import SimpleNamespace
import hashlib,json,zipfile
import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient
from embodied_contracts.models import *
from embodied_contracts.generator_packages import *
from embodied_mock.fixtures import seed
from embodied_mock.control import create_app
ROOT=Path(__file__).resolve().parents[1]
def base():
    c,_,_=seed();return c['runtime_portable_mock_a_v1'],c['recipe_portable_script_mock_v1']
def fake_dist(g,calls=None):
    ep=SimpleNamespace(group=GROUP,name=g.entry_point_name,value=g.entry_point_value,load=lambda:(calls.append('load') if calls is not None else None) or (lambda:'toy'))
    return SimpleNamespace(metadata={'Name':g.distribution},version=g.version,entry_points=[ep])
def distributions(m):return [fake_dist(g) for g in m.generator_installations]
def eval_only():
    r,_=base();d=r.model_dump();d.update(supported_modes=['EVALUATION'],generator_ids=[],generator_installations=[],dependency_lock_ref=None);return RuntimeBundleRelease.model_validate(d)
def test_evaluation_runtime_has_no_generators():verify_installed(manifest_from_runtime(eval_only()),[])
@pytest.mark.parametrize('field,value',[('generator_installations',[]),('generator_ids',[]),('dependency_lock_ref',None),('supported_modes',['EVALUATION']),('supported_modes',[])])
def test_inventory_rejects_inconsistent_declaration(field,value):
    d=base()[0].model_dump();d[field]=value
    with pytest.raises(ValidationError):RuntimeBundleRelease.model_validate(d)
def test_eval_image_must_not_have_hidden_plugin():
    with pytest.raises(GeneratorPackageError,match='inventory'):verify_installed(manifest_from_runtime(eval_only()),[fake_dist(base()[0].generator_installations[0])])
def test_native_controller_is_not_a_generator_plugin():verify_installed(manifest_from_runtime(eval_only()),[SimpleNamespace(metadata={'Name':'native-controller'},version='3.0',entry_points=[])])
def test_exact_recipe_pin_required():
    r,g=base();d=g.model_dump();del d['generator_release_id']
    with pytest.raises(ValidationError):GenerationRecipe.model_validate(d)
    assert select_generator(r,g).generator_release_id==g.generator_release_id
@pytest.mark.parametrize('field,value,code',[('generator_release_id','uninstalled_r2','GENERATOR_VERSION_MISMATCH'),('method','DEMO_AUGMENT','GENERATOR_CAPABILITY_MISMATCH'),('command_mode','NATIVE_ACTION','GENERATOR_CAPABILITY_MISMATCH')])
def test_wrong_recipe_pin_or_mode(field,value,code):
    r,g=base()
    with pytest.raises(GeneratorPackageError) as e:select_generator(r,g.model_copy(update={field:value}))
    assert e.value.code==code
@pytest.mark.parametrize('version',['>=1.0','latest','1.*','notversion'])
def test_versions_must_be_exact(version):
    d=base()[0].generator_installations[0].model_dump();d['version']=version
    with pytest.raises(ValidationError):GeneratorInstallation.model_validate(d)
def test_generator_installation_is_unambiguous():
    d=base()[0].model_dump();d['generator_installations'].append(d['generator_installations'][0])
    with pytest.raises(ValidationError):RuntimeBundleRelease.model_validate(d)
def test_one_distribution_cannot_install_conflicting_versions():
    d=base()[0].model_dump();a,b=d['generator_installations'];b['distribution']=a['distribution'];b['version']='2.0'
    with pytest.raises(ValidationError):RuntimeBundleRelease.model_validate(d)
def test_real_published_installation_requires_evidence():
    d=base()[0].model_dump();d['is_mock']=False
    with pytest.raises(ValidationError,match='evidence'):RuntimeBundleRelease.model_validate(d)
def test_post_build_evidence_is_not_in_embedded_manifest():
    d=base()[0].model_dump();d['is_mock']=False
    for g in d['generator_installations']:g['validation_evidence_refs']=[dict(artifact_id='proof_ci',sha256='a'*64,size_bytes=4)]
    r=RuntimeBundleRelease.model_validate(d);m=manifest_from_runtime(r);assert all(not g.validation_evidence_refs for g in m.generator_installations);verify_runtime_manifest(r,m)
def test_source_shared_across_runtimes_not_separate_script_forks():
    c,_,_=seed();a=c['runtime_portable_mock_a_v1'];b=c['runtime_portable_mock_b_v1']
    assert a.generator_installations==b.generator_installations and a.backend==b.backend=='MOCK';validate_catalog_inventory([a,b]);assert len(affected_runtimes([a,b],a.generator_installations[0].generator_release_id))==2
def test_one_logical_release_cannot_change_source_in_another_image():
    a,_=base();b=a.model_copy(deep=True);b.generator_installations[0].source_commit='f'*40
    with pytest.raises(GeneratorPackageError) as e:validate_catalog_inventory([a,b])
    assert e.value.code=='GENERATOR_RELEASE_CONFLICT'
def test_platform_specific_wheel_allowed_for_same_source():
    a,_=base();b=a.model_copy(deep=True);b.generator_installations[0].wheel_ref.sha256='f'*64;validate_catalog_inventory([a,b])
def test_build_manifest_has_no_self_image_digest():
    m=manifest_from_runtime(base()[0]);assert 'image_ref' not in m.model_dump();d=m.model_dump();d['image_ref']='a'
    with pytest.raises(ValidationError):GeneratorBuildManifest.model_validate(d)
def test_startup_manifest_mismatch():
    r,_=base();m=manifest_from_runtime(r);m.runtime_bundle_release_id='other_runtime'
    with pytest.raises(GeneratorPackageError):verify_runtime_manifest(r,m)
@pytest.mark.parametrize('change,code',[('missing','GENERATOR_INVENTORY_MISMATCH'),('duplicate','GENERATOR_ENTRY_POINT_AMBIGUOUS'),('version','GENERATOR_VERSION_MISMATCH'),('target','GENERATOR_ENTRY_POINT_MISMATCH')])
def test_installed_metadata_checks_before_import(change,code):
    m=manifest_from_runtime(base()[0]);ds=distributions(m)
    if change=='missing':ds.pop()
    if change=='duplicate':ds.append(ds[0])
    if change=='version':ds[0].version='9.0'
    if change=='target':ds[0].entry_points[0].value='wrong:factory'
    with pytest.raises(GeneratorPackageError) as e:verify_installed(m,ds)
    assert e.value.code==code
def test_load_imports_only_selected_verified_factory():
    r,g=base();m=manifest_from_runtime(r);calls=[];assert load_generator_factory(r,g,m,[fake_dist(x,calls) for x in m.generator_installations])()=='toy';assert calls==['load']
def test_bad_recipe_does_not_import_code():
    r,g=base();m=manifest_from_runtime(r);calls=[]
    with pytest.raises(GeneratorPackageError):load_generator_factory(r,g.model_copy(update={'generator_release_id':'bad_release'}),m,[fake_dist(x,calls) for x in m.generator_installations])
    assert not calls
def build_test_wheel(tmp):
    d=base()[0].model_dump();d['generator_ids']=d['generator_ids'][:1];d['generator_installations']=d['generator_installations'][:1];g=d['generator_installations'][0]
    name=g['distribution'].replace('-','_');fname=f'{name}-1.0.0-py3-none-any.whl';path=tmp/fname;prefix=f'{name}-1.0.0.dist-info'
    with zipfile.ZipFile(path,'w') as z:
        z.writestr(prefix+'/METADATA',f'Metadata-Version: 2.1\nName: {g["distribution"]}\nVersion: 1.0.0\n')
        z.writestr(prefix+'/entry_points.txt',f'[{GROUP}]\n{g["entry_point_name"]} = {g["entry_point_value"]}\n')
    raw=path.read_bytes();g['wheel_filename']=fname;g['wheel_ref'].update(sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw))
    lock=f'{g["distribution"]}==1.0.0 --hash=sha256:{g["wheel_ref"]["sha256"]}\n'.encode();d['dependency_lock_ref'].update(sha256=hashlib.sha256(lock).hexdigest(),size_bytes=len(lock))
    return manifest_from_runtime(RuntimeBundleRelease.model_validate(d)),path,lock
def test_wheel_bytes_and_metadata_verified(tmp_path):
    m,p,l=build_test_wheel(tmp_path);verify_manifest_wheels(m,tmp_path,l)
@pytest.mark.parametrize('bad',['wheel','lock','missing'])
def test_build_rejects_tamper_or_missing(tmp_path,bad):
    m,p,l=build_test_wheel(tmp_path)
    if bad=='wheel':p.write_bytes(p.read_bytes()+b'x')
    if bad=='lock':l+=b'x'
    if bad=='missing':p.unlink()
    with pytest.raises(GeneratorPackageError):verify_manifest_wheels(m,tmp_path,l)
def test_http_rejects_version_mismatch_before_job_creation():
    app=create_app();c=TestClient(app);c.headers['Authorization']='Bearer dev:project_a:developer';app.state.store.catalog['recipe_portable_script_mock_v1'].generator_release_id='uninstalled_release'
    body=json.loads((ROOT/'examples/portability/generation.mock_a.json').read_text());r=c.post('/v1/projects/project_a/generations',json=body,headers={'Idempotency-Key':'version'})
    assert r.status_code==409 and r.json()['code']=='GENERATOR_VERSION_MISMATCH';assert not app.state.store.jobs and not app.state.store.attempts
def test_existing_request_cannot_override_package_or_image():
    d=json.loads((ROOT/'examples/portability/generation.mock_a.json').read_text());d['generator_release_id']='override'
    with pytest.raises(ValidationError):GenerationCreate.model_validate(d)
def test_generation_dependency_layer_preserves_core():
    c=b'engine==1.0 --hash=sha256:'+b'a'*64+b'\n';verify_base_lock_subset(c,c+b'generator==2.0 --hash=sha256:'+b'b'*64+b'\n')
@pytest.mark.parametrize('change',['version','hash','missing'])
def test_generation_layer_cannot_silently_change_engine(change):
    c=b'engine==1.0 --hash=sha256:'+b'a'*64+b'\n';f=c
    if change=='version':f=c.replace(b'1.0',b'2.0')
    if change=='hash':f=c.replace(b'a'*64,b'b'*64)
    if change=='missing':f=b''
    with pytest.raises(GeneratorPackageError) as e:verify_base_lock_subset(c,f)
    assert e.value.code=='GENERATOR_CORE_LOCK_CHANGED'
@pytest.mark.parametrize('line',[b'foo>=1.0',b'foo==1.0',b'-r other.txt',b'git+https://example.invalid/repo',b'foo==1.* --hash=sha256:'+b'a'*64])
def test_lock_rejects_unresolved_or_unhashed_inputs(line):
    with pytest.raises(GeneratorPackageError):parse_locked_requirements(line)
def test_lock_backslash_and_comments():assert parse_locked_requirements(b'# comment\nfoo==1.0 \\\n --hash=sha256:'+b'a'*64+b'\n')['foo'][0]=='1.0'
def test_templates_have_selective_targets_and_no_runtime_installer():
    d=(ROOT/'deploy/Dockerfile.runtime').read_text();assert 'AS evaluation-runtime' in d and 'AS generation-runtime' in d;assert '--base-lock /opt/build/runtime.requirements.lock' in d;assert 'pip install' not in (ROOT/'deploy/entrypoint.sh').read_text()
def test_catalog_publish_rejects_same_release_different_source():
    app=create_app();c=TestClient(app);d=base()[0].model_dump(mode='json');d['release_id']='new_runtime_invalid';d['generator_installations'][0]['source_commit']='f'*40
    r=c.post('/internal/v1/catalog:publish',json={'item':d},headers={'Authorization':'Bearer dev-worker'});assert r.status_code==409 and r.json()['code']=='GENERATOR_RELEASE_CONFLICT';assert 'new_runtime_invalid' not in app.state.store.catalog
def test_catalog_publish_allows_same_source_new_runtime():
    c=TestClient(create_app());d=base()[0].model_dump(mode='json');d['release_id']='new_runtime_valid';d['image_ref']='example.invalid/new@sha256:'+'d'*64
    assert c.post('/internal/v1/catalog:publish',json={'item':d},headers={'Authorization':'Bearer dev-worker'}).status_code==201
