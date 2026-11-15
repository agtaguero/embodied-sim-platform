import copy
import hashlib
import io
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import libero_registry_sources as registry
from local_platform.generation import libero_registry_prepare as prepare
from local_platform.generation.dataset import digest
from local_platform.generation.source_replay import file_hash


def test_fixed_registry_covers_exactly_all_native_libero_tasks_without_rebinding_existing_six():
    from local_platform.runners.libero import resolve_task
    from local_platform.generation.source_replay import definitions as old
    from local_platform.generation.source_replay_libero_suites.source import definitions as suites
    entries=registry.registry()['entries']; sources=registry.definitions()
    assert len(entries)==130 and len(sources)==124
    existing={s['task_id']:s for s in old()+suites() if s['benchmark_id']=='libero'}
    assert len(existing)==6
    for e in entries:
        task=resolve_task(e['task_id'])
        if 'existing_binding' in e:
            assert e['existing_binding']['source_id']==existing[e['task_id']]['id']
        else:
            s=e['source'];assert s['source_task_binding']['native_bddl_sha256']==task['bddl_sha256']
            assert s['source_task_binding']['bddl_file_name']=='libero/libero/'+task['bddl_file']
            assert s['url'].endswith('/'+task['suite']+'/'+task['native_id']+'_demo.hdf5')
    assert sum(s['size_bytes'] for s in sources)==96997707358


@pytest.fixture
def source_file(tmp_path,monkeypatch):
    path=tmp_path/'fixture.hdf5'
    binding={'bddl_file_name':'libero/libero/bddl_files/libero_goal/test.bddl','tag':'libero-v1',
             'problem_info':{'problem_name':'unit','language_instruction':'test'},
             'legacy_bddl_file_name':'chiliocosm/test.bddl','native_bddl_sha256':'native-sha'}
    with h5py.File(path,'w') as data:
        group=data.create_group('data')
        group.attrs['bddl_file_name']=binding['bddl_file_name'];group.attrs['tag']='libero-v1'
        group.attrs['problem_info']=json.dumps(binding['problem_info'])
        group.attrs['env_args']=json.dumps({'bddl_file':binding['legacy_bddl_file_name'],
             'env_kwargs':{'bddl_file_name':binding['legacy_bddl_file_name'],'robots':['Panda'],'control_freq':20,'controller_configs':{'type':'OSC_POSE'}}})
        for i in range(2):
            episode=group.create_group(f'demo_{i}')
            episode.create_dataset('actions',data=np.zeros((3+i,7),dtype=np.float64))
            episode.create_dataset('states',data=np.zeros((3+i,12),dtype=np.float64))
            episode.attrs['model_file']='<mujoco/>'
    source={'id':'libero-official-goal-000','url':'https://fixed.invalid/fixture.hdf5','benchmark_id':'libero','task_id':'libero_goal/test',
        'robot_id':'Panda','control_mode':'OSC_POSE','archive':'hdf5','sha256':file_hash(path),'size_bytes':path.stat().st_size,
        'source_task_binding':binding}
    source['files']={'trajectory.h5':{k:source[k] for k in ('sha256','size_bytes')}}
    monkeypatch.setattr(registry,'definition',lambda key:source if key==source['id'] else (_ for _ in ()).throw(ValueError('Unknown source')))
    from local_platform.runners import libero
    monkeypatch.setattr(libero,'resolve_task',lambda _: {'bddl_sha256':'native-sha'})
    return tmp_path,source,path.read_bytes()


def plan_for(root,source):
    return prepare.make_plan([source['id']],root,max_source_bytes=source['size_bytes'],max_network_bytes=4*source['size_bytes'],
          minimum_free_bytes=0,other_reserved_bytes=0,output_reserved_bytes=0)


def opener_for(source,raw,calls):
    def open_(request,timeout):
        calls.append(request.get_header('Range'));start,end=map(int,calls[-1].removeprefix('bytes=').split('-'))
        result=io.BytesIO(raw[start:end+1]);result.status=206
        result.headers={'Content-Range':f'bytes {start}-{end}/{source["size_bytes"]}','ETag':'pinned'}
        return result
    return open_


def test_plan_preview_and_repeated_apply_are_bounded_hardlinked_and_idempotent(source_file):
    root,source,raw=source_file;plan=plan_for(root,source);calls=[]
    state_path=root/'preparation/state.json'
    state=prepare.apply_plan(plan,state_path,opener=opener_for(source,raw,calls))
    assert state['status']=='completed' and len(calls)==1
    assert state['sources'][source['id']]['min_source_steps']==3
    assert state['sources'][source['id']]['max_source_steps']==4
    installed=root/'.local-data/source-replay'/source['id']/'trajectory.h5'
    archive=root/'.cache/downloads/source-replay/libero-registry'/f"{source['id']}.hdf5"
    assert installed.stat().st_ino==archive.stat().st_ino and installed.read_bytes()==raw
    previous=installed.stat().st_mtime_ns
    again=prepare.apply_plan(plan,state_path,opener=lambda *_:pytest.fail('complete source must not be downloaded again'))
    assert again['status']=='completed' and installed.stat().st_mtime_ns==previous
    identity=registry.source_identity(source['id'],root,fresh=True)
    assert len(identity['episodes'])==2
    spec={'execution':{'official_source':identity,'runtime_root':str(root)},
          'recipe':{**source,'method':'SOURCE_REPLAY','provider':registry.PROVIDER},'request':{'max_candidates':2}}
    assert registry.verify_source(spec)==identity
    spec['request']['max_candidates']=3
    with pytest.raises(ValueError,match='budget'):registry.verify_source(spec)


def test_plan_budget_and_tampering_are_rejected_without_installing(source_file):
    root,source,raw=source_file
    with pytest.raises(ValueError,match='source-byte budget'):
        prepare.make_plan([source['id']],root,max_source_bytes=1)
    assert not (root/'.cache').exists()
    plan=plan_for(root,source);changed=copy.deepcopy(plan);changed['source_ids']=['not-registered']
    with pytest.raises(ValueError,match='plan or registry'):
        prepare.apply_plan(changed,root/'state.json')
    changed['sha256']=digest({k:v for k,v in changed.items() if k!='sha256'})
    with pytest.raises(ValueError,match='Unknown source'):
        prepare.apply_plan(changed,root/'state.json')


def test_invalid_native_metadata_preserves_download_and_never_publishes(source_file):
    root,source,raw=source_file;source['source_task_binding']['tag']='incompatible';plan=plan_for(root,source)
    state=prepare.apply_plan(plan,root/'state.json',opener=opener_for(source,raw,[]))
    assert state['status']=='partial' and 'metadata differs' in state['sources'][source['id']]['error']
    assert not (root/'.local-data/source-replay'/source['id']).exists()
    assert (root/'.cache/downloads/source-replay/libero-registry'/f"{source['id']}.hdf5").read_bytes()==raw


def test_existing_unrecognized_installation_is_preserved(source_file):
    root,source,raw=source_file;destination=root/'.local-data/source-replay'/source['id'];destination.mkdir(parents=True)
    user=destination/'user.txt';user.write_text('preserve')
    with pytest.raises(ValueError,match='尚未准备'):plan_for(root,source)
    assert user.read_text()=='preserve'
