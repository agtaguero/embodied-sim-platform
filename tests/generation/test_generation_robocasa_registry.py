"""Selected source closures and lineage must survive registry expansion."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation import robocasa_registry_sources as source
from local_platform.generation import source_replay
from local_platform.generation import source_replay_robocasa_registry as replay
from local_platform.data_assets.dataset import atomic_json
from local_platform.native.content import digest
from local_platform.generation.native import CandidateStop


def installed(tmp_path, monkeypatch, payload=b'<mujoco><worldbody><geom size="1 1 1"/></worldbody></mujoco>', suffix='.xml'):
    source_id = 'robocasa-unit-v1'
    asset = source.ASSET_PREFIXES[0]+'fixtures/counter/model'+suffix
    path = source.resource_path(asset, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    item = dict(path=asset, size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    bootstrap = tmp_path/'bootstrap'
    bootstrap.mkdir()
    manifest_path = bootstrap/(source_id+'.json')
    atomic_json(manifest_path, dict(schema_version='robocasa-registry-bootstrap.v1', task_id='PickPlaceCabinetToCounter',
        source_archive_sha256='a'*64, source_episode_count=1, resources=[item]))
    definition = dict(id=source_id, benchmark_id='robocasa', task_id='PickPlaceCabinetToCounter', robot_id='PandaOmron',
        control_mode='HYBRID_MOBILE_BASE_OSC_POSE', method='SOURCE_REPLAY', sha256='a'*64, size_bytes=100,
        episode_count=1, bootstrap_manifest=manifest_path.name, bootstrap_assets_sha256=source.file_hash(manifest_path),
        source_index_sha256='b'*64, dataset_meta_sha256='c'*64, native_action_permutation=[5,6,7,8,9,10,11,0,1,2,3,4])
    index = dict(schema_version='robocasa-registry-index.v1', files=[], assets=[item],
        bootstrap_assets_sha256=definition['bootstrap_assets_sha256'],
        episodes=[dict(key='episode_000000',steps=2,state_width=3,fixture_refs={'counter':'counter_1'},metadata_sha256='d'*64)])
    definition['source_index_sha256'] = digest(index)
    registry = tmp_path/'registry.json'
    atomic_json(registry, dict(schema_version='robocasa-source-registry.v1',sources=[definition]))
    monkeypatch.setattr(source,'REGISTRY',registry)
    monkeypatch.setattr(source,'BOOTSTRAP_DIRECTORY',bootstrap)
    monkeypatch.setattr(source,'build_index',lambda *args:index)
    directory=tmp_path/'.local-data/source-replay'/source_id
    directory.mkdir(parents=True)
    atomic_json(directory/'manifest.json',dict(source=definition,index=index))
    return definition,path,registry,manifest_path


@pytest.mark.parametrize('payload,suffix',[(b'<mujoco><worldbody><geom size="1 1 1"/></worldbody></mujoco>','.xml'),
                                          (b'counter:\n  size: 1\n','.yaml'),(b'fixed-native-mesh','.obj')])
def test_every_selected_semantic_or_bootstrap_geometry_byte_is_bound(tmp_path,monkeypatch,payload,suffix):
    fixed,path,_,_=installed(tmp_path,monkeypatch,payload,suffix)
    source.source_identity(fixed['id'],tmp_path,fresh=suffix!='.yaml')
    path.write_bytes(payload[:-1]+bytes([payload[-1]^1]))
    with pytest.raises(ValueError,match='checksum differs'):
        source.source_identity(fixed['id'],tmp_path,fresh=True)


def test_unrelated_registry_addition_preserves_selected_source_and_provider(tmp_path,monkeypatch):
    from local_platform.generation.provider_registry import code_identity
    fixed,_,registry,_=installed(tmp_path,monkeypatch)
    before=source.source_identity(fixed['id'],tmp_path,fresh=True)
    code=code_identity('robocasa_registry_source_replay')
    extra=deepcopy(fixed)
    extra.update(id='robocasa-unrelated-v1',task_id='PickPlaceCounterToStove',bootstrap_manifest='robocasa-unrelated-v1.json')
    atomic_json(registry,dict(schema_version='robocasa-source-registry.v1',sources=[fixed,extra]))
    assert source.source_identity(fixed['id'],tmp_path,fresh=True)==before
    assert code_identity('robocasa_registry_source_replay')==code


@pytest.mark.parametrize('change', ['task','archive','count','resource'])
def test_manifest_cannot_be_rebound_to_another_source(tmp_path,monkeypatch,change):
    fixed,_,_,manifest=installed(tmp_path,monkeypatch)
    value=json.loads(manifest.read_text())
    field={'task':'task_id','archive':'source_archive_sha256','count':'source_episode_count'}
    if change=='resource':value['resources'][0]['path']='../outside.xml'
    else:value[field[change]]='another' if change!='count' else 2
    atomic_json(manifest,value)
    # Even a newly hashed manifest still has to match its selected source.
    fixed['bootstrap_assets_sha256']=source.file_hash(manifest)
    with pytest.raises(ValueError):source.semantic_assets(fixed,tmp_path,fresh=True)


@pytest.mark.parametrize('payload,suffix',[(b'<mujoco><include file="outside.xml"/></mujoco>','.xml'),
    (b'<mujoco><extension><plugin plugin="x"/></extension></mujoco>','.xml'),
    (b'<!DOCTYPE mujoco [<!ENTITY x "x">]><mujoco/>','.xml'),
    (b'!!python/object/apply:os.system ["false"]','.yaml')])
def test_bootstrap_data_cannot_load_code_or_indirect_unbound_xml(tmp_path,monkeypatch,payload,suffix):
    fixed,_,_,_=installed(tmp_path,monkeypatch,payload,suffix)
    with pytest.raises(ValueError):source.semantic_assets(fixed,tmp_path,fresh=True)


@pytest.mark.parametrize('bad',['../secret.xml','/secret.xml',source.ASSET_PREFIXES[0]+'fixtures/../secret.xml',
    source.ASSET_PREFIXES[0]+'fixtures//counter.xml',source.ASSET_PREFIXES[0]+'fixtures/code.py'])
def test_resource_paths_are_canonical_and_limited_to_native_asset_types(bad):
    with pytest.raises(ValueError):source.resource_path(bad,'/runtime')


def test_install_id_cannot_create_a_new_cross_split_source_family(tmp_path,monkeypatch, execution_capacity):
    from local_platform.generation_control.service import GenerationService
    fixed,_,_,_=installed(tmp_path,monkeypatch)
    current=source.source_identity(fixed['id'],tmp_path,fresh=True)
    first={'execution':{'official_source':current},'request':{'seed':0}}
    second=deepcopy(first)
    second['execution']['official_source']['source']['id']='another-install-id'
    second['execution']['official_source']['source']['bootstrap_assets_sha256']='e'*64
    assert source_replay.source_family(first,0)==source_replay.source_family(second,0)
    recipe={**{k:fixed[k] for k in ('benchmark_id','task_id','robot_id','control_mode','method')},
        'id':'unit-source','available':True,'provider':'unit','identity_sha256':'fixed',
        'backend_id':'mujoco','execution':second['execution']}
    service=GenerationService(SimpleNamespace(directory=tmp_path/'control',compute_lock=execution_capacity),
                              lambda:{'items':[recipe],'coverage':[]})
    atomic_json(service.root/'source-families.json',{source_replay.source_family(first,0):'TRAIN'})
    assert service.create_plan(dict(recipe_id='unit-source',split='DEV',seed=0,max_candidates=1))['status']=='BLOCKED'
    with pytest.raises(ValueError,match='cannot repeat'):source_replay.selected_episode(second,1)


def native_initial():
    initial=np.array([0.,1.,2.],dtype=np.float64)
    env=SimpleNamespace(fixture_refs={'counter':SimpleNamespace(name='counter_1')},
        sim=SimpleNamespace(get_state=lambda:initial.copy(),model=SimpleNamespace(opt=SimpleNamespace(timestep=.002),na=0)),
        control_freq=20,action_spec=(np.zeros(12),np.ones(12)),_check_success=lambda:False)
    meta={'fixture_refs':{'counter':'counter_1'}}
    return env,meta,initial


def test_initial_state_requires_original_fixture_selection_and_no_initial_success():
    env,meta,initial=native_initial()
    assert replay.validate_initial_state(env,meta,meta,initial)==meta['fixture_refs']
    env.fixture_refs['counter'].name='another-counter'
    with pytest.raises(ValueError,match='fixture references'):replay.validate_initial_state(env,meta,meta,initial)
    env.fixture_refs['counter'].name='counter_1';env._check_success=lambda:True
    with pytest.raises(CandidateStop,match='initial_state_success'):replay.validate_initial_state(env,meta,meta,initial)
    env._check_success=lambda:False
    with pytest.raises(CandidateStop,match='restoration_differs'):replay.validate_initial_state(env,meta,meta,initial+.1)


def test_nonzero_mobile_commands_are_submitted_once_on_native_failure(monkeypatch):
    from local_platform.generation.native import EpisodeBuffer
    import time
    raw=np.array([[.1,-.2,.3,.4,-1.,.6,.7,.8,.9,-.5,.2,1.]],dtype=np.float64)
    commands=[]
    def fail(command):commands.append(command.copy());raise RuntimeError('native physics failed')
    env=SimpleNamespace(sim=SimpleNamespace(data=SimpleNamespace(time=0)),step=fail)
    buffer=EpisodeBuffer(2,10000,time.monotonic()+10)
    buffer.reset({'obs__q':np.zeros(1)})
    with pytest.raises(RuntimeError,match='native physics'):replay.execute_commands(env,raw,buffer)
    assert len(commands)==1 and np.array_equal(commands[0],raw[0,[5,6,7,8,9,10,11,0,1,2,3,4]])


def test_catalog_expansion_preserves_every_old_recipe_identity(monkeypatch,tmp_path):
    from local_platform.generation import catalog
    fixed_sources=source.definitions()
    monkeypatch.setattr(catalog,'runtime_root',lambda:tmp_path)
    monkeypatch.setattr(catalog,'_runtime',lambda *a:{'available':False,'reason':'uninstalled fixture','python':'/fixed/python'})
    monkeypatch.setattr(catalog,'_evidence',lambda:{})
    monkeypatch.setattr(source,'definitions',lambda:[])
    before={x['id']:x for x in catalog.get_catalog()['items']}
    monkeypatch.setattr(source,'definitions',lambda:fixed_sources)
    after={x['id']:x for x in catalog.get_catalog()['items']}
    assert len(after)==len(before)+len(fixed_sources)
    assert all(after[key]==value for key,value in before.items())
    added=[x for key,x in after.items() if key not in before]
    assert all(x['provider']=='robocasa_registry_source_replay' and not x['available'] for x in added)


def test_registry_catalog_verifies_selected_yaml_bytes_without_runtime_parsers(tmp_path, monkeypatch):
    from local_platform.generation.catalog_identity_cache import robocasa_source_identity
    import builtins
    fixed, _, registry, _ = installed(tmp_path, monkeypatch, b'counter:\n  size: 1\n', '.yaml')
    (tmp_path/'.local-data/source-replay'/fixed['id']/'data/extras/episode_000000').mkdir(parents=True)
    expected = source.source_identity(fixed['id'], tmp_path)
    original_import = builtins.__import__
    def no_native_parsers(name, *args, **kwargs):
        if name == 'yaml' or name.startswith('pyarrow'):
            raise AssertionError('Catalog must not import native source parsers')
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', no_native_parsers)
    assert robocasa_source_identity(source.source_identity, fixed['id'], tmp_path) == expected
    extra = deepcopy(fixed)
    extra.update(id='robocasa-unrelated-v1', task_id='PickPlaceCounterToStove',
                 bootstrap_manifest='robocasa-unrelated-v1.json')
    atomic_json(registry, dict(schema_version='robocasa-source-registry.v1', sources=[fixed, extra]))
    # The unrelated bootstrap file does not exist and must never be read.
    assert robocasa_source_identity(source.source_identity, fixed['id'], tmp_path) == expected


def test_registry_catalog_bypasses_stale_asset_hashes(tmp_path, monkeypatch):
    from local_platform.generation.catalog_identity_cache import robocasa_source_identity
    fixed, asset, _, _ = installed(tmp_path, monkeypatch)
    (tmp_path/'.local-data/source-replay'/fixed['id']/'data/extras/episode_000000').mkdir(parents=True)
    original_sha = source.file_hash(asset)
    from local_platform.data_assets import source_integrity
    monkeypatch.setattr(source_integrity, 'cached_hash', lambda path, stamp: original_sha)
    expected = source.source_identity(fixed['id'], tmp_path)
    asset.write_bytes(asset.read_bytes().replace(b'1 1 1', b'2 1 1'))
    assert source.source_identity(fixed['id'], tmp_path) == expected
    with pytest.raises(ValueError, match='checksum differs'):
        robocasa_source_identity(source.source_identity, fixed['id'], tmp_path)


@pytest.mark.parametrize('extra', ['file', 'episode_directory'])
def test_registry_catalog_rejects_unindexed_data(tmp_path, monkeypatch, extra):
    from local_platform.generation.catalog_identity_cache import robocasa_source_identity
    fixed, _, _, _ = installed(tmp_path, monkeypatch)
    data = tmp_path/'.local-data/source-replay'/fixed['id']/'data'
    (data/'extras/episode_000000').mkdir(parents=True)
    robocasa_source_identity(source.source_identity, fixed['id'], tmp_path)
    if extra == 'file':
        (data/'unindexed.parquet').write_bytes(b'unindexed')
    else:
        (data/'extras/episode_999999').mkdir()
    with pytest.raises(ValueError, match='source inventory'):
        robocasa_source_identity(source.source_identity, fixed['id'], tmp_path)
