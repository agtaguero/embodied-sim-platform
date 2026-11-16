from types import SimpleNamespace
import time

import numpy as np
import pytest

from local_platform.generation import robocasa_sources as source
from local_platform.generation.robocasa_shared import replay
from local_platform.generation.native import CandidateStop, EpisodeBuffer


def test_native_permutation_preserves_original_float64_values():
    raw = np.arange(36,dtype=np.float64).reshape(3,12) + np.float64(.12345678912345)
    out = replay.native_actions(raw)
    assert out.dtype == raw.dtype
    assert np.array_equal(out[:,7:11],raw[:,:4])
    assert np.array_equal(out[:,:7],raw[:,5:])
    assert np.array_equal(out[:,11],raw[:,4])
    with pytest.raises(ValueError):replay.native_actions(raw.astype(np.float32))


def test_asset_relocation_allows_reviewed_internal_parent_path_only():
    path = source.asset_path('/old/robocasa/models/assets/fixtures/cabinets/../../textures/ceramic.png','/runtime')
    assert str(path).endswith('fixtures/cabinets/../../textures/ceramic.png')
    assert source.asset_logical_path(path, '/runtime') == source.ASSET_PREFIX + 'fixtures/cabinets/../../textures/ceramic.png'
    for value in ('/old/robocasa/models/assets/../../../secret','https://example/model.obj','/arbitrary/model.obj'):
        with pytest.raises(ValueError):source.asset_path(value,'/runtime')
    with pytest.raises(ValueError):source.relative_path('../outside')
    with pytest.raises(ValueError):
        source.asset_logical_path('/runtime/.runtimes/sources/robocasa-source/robocasa/models/assets/../../outside', '/runtime')


def test_fixed_asset_names_use_new_sources_without_legacy_execution_fallback(tmp_path):
    name = source.ASSET_PREFIX + 'fixtures/sink/model.xml'
    current = source.manifest_asset_path(name, tmp_path)
    assert current == tmp_path / '.runtimes/sources/robocasa-source/robocasa/models/assets/fixtures/sink/model.xml'
    assert source.asset_logical_path(current, tmp_path) == name
    # A retained historical tree cannot satisfy the new physical installation.
    historical = tmp_path / name
    historical.parent.mkdir(parents=True)
    historical.write_text('<mujoco/>')
    assert not current.exists()
    for bad in ('../outside', name.replace('fixtures/', '../'),
                name.replace('robocasa-source', 'unregistered-source')):
        with pytest.raises(ValueError):
            source.manifest_asset_path(bad, tmp_path)


class Native:
    def __init__(self,success,done=None,dt=.05):
        self.success,self.done_flags,self.dt=success,done or [False]*len(success),dt
        self.done=False
        self.sim=SimpleNamespace(data=SimpleNamespace(time=.5),forward=lambda:None,
                                 get_state=lambda:SimpleNamespace(flatten=lambda:np.array([self.sim.data.time])))
        self.index=0
        self.submitted=[]
    def step(self,command):
        self.submitted.append(command.copy());self.index+=1;self.sim.data.time+=self.dt
        self.done=self.done_flags[self.index-1]
        return {},float(self._check_success()),self.done,{}
    def _check_success(self):return self.success[self.index-1] if self.index else False
    def _get_observations(self,*,force_update=False):
        assert force_update
        return {}
    def reward(self,command):return float(self._check_success())


def run(monkeypatch,env):
    def frame(env,obs,*,native_done=False):
        return {'state__native_success':np.asarray(env._check_success()),
                'state__native_done':np.asarray(native_done),
                'obs__rgb':np.full((2,2,3),env.index,np.uint8)}
    monkeypatch.setattr(replay,'observation_frame',frame)
    raw=np.arange(len(env.success)*12,dtype=np.float64).reshape(-1,12)
    buffer=EpisodeBuffer(10,10000,time.monotonic()+10)
    buffer.reset(frame(env,{}))
    first=replay.execute_commands(env,raw,buffer)
    return raw,first,buffer.finish()


def test_first_success_does_not_terminate_or_discard_source_suffix(monkeypatch):
    env=Native([True,False,True])
    raw,first,arrays=run(monkeypatch,env)
    assert first==1 and len(env.submitted)==3
    assert np.array_equal(arrays['command__source_lerobot_action'],raw)
    assert arrays['state__native_success'].tolist()==[False,True,False,True]
    assert arrays['state__native_done'].tolist()==[False]*4
    assert arrays['terminated'].tolist()==[False,False,True]
    assert arrays['sim_time_ns'].tolist()==[0,50000000,100000000,150000000]


def test_transient_success_with_failed_final_state_is_rejected(monkeypatch):
    with pytest.raises(CandidateStop,match='without_final_native_success'):
        run(monkeypatch,Native([True,False]))


def test_early_native_done_and_extra_physics_step_are_rejected(monkeypatch):
    with pytest.raises(CandidateStop,match='before_source_exhausted'):
        run(monkeypatch,Native([True,True],[True,False]))
    with pytest.raises(ValueError,match='clock differs'):
        run(monkeypatch,Native([True],dt=.1))


def bootstrap_fixture(tmp_path, monkeypatch, data=b'<mujoco><worldbody><geom name="reg_basin" size="1 1 1"/></worldbody></mujoco>', suffix='.xml'):
    import hashlib
    import json
    name = source.ASSET_PREFIX + 'fixtures/sink/model' + suffix
    path = source.manifest_asset_path(name, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    item = dict(path=name, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    manifest = tmp_path/'bootstrap.json'
    manifest.write_text(json.dumps(dict(schema_version='robocasa-bootstrap-assets.v1',
        task_id='PickPlaceCounterToSink', source_episode_count=108, resources=[item])))
    monkeypatch.setattr(source, 'SEMANTIC_ASSETS', manifest)
    return path, manifest, item


def test_source_identity_rejects_bootstrap_fixture_geometry_change(tmp_path, monkeypatch):
    import hashlib
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.native.content import digest
    path, manifest, item = bootstrap_fixture(tmp_path, monkeypatch)
    semantic_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    index = dict(schema_version='robocasa-source-index.v2', files=[], assets=[item],
                 episodes=[dict(key='episode_000000', steps=1, state_width=3)],
                 semantic_assets_sha256=semantic_sha)
    definition = dict(id='fixture-v2', episode_count=1, source_index_sha256=digest(index),
                      semantic_assets_sha256=semantic_sha)
    monkeypatch.setattr(source, 'definition', lambda value: definition)
    monkeypatch.setattr(source, 'build_index', lambda *args: index)
    directory = tmp_path/'.local-data/source-replay/fixture-v2'
    directory.mkdir(parents=True)
    atomic_json(directory/'manifest.json', dict(source=definition, index=index))
    assert source.source_identity('fixture-v2', tmp_path, fresh=True)['semantic_assets_sha256'] == semantic_sha
    # Equal-size untracked fixture changes affect native success and must fail.
    path.write_bytes(path.read_bytes().replace(b'1 1 1', b'9 9 9'))
    with pytest.raises(ValueError, match='checksum differs'):
        source.source_identity('fixture-v2', tmp_path, fresh=True)


def test_official_parent_spelling_survives_real_parquet_index_readback(tmp_path, monkeypatch):
    import gzip
    import hashlib
    import json
    import os
    import pyarrow as pa
    import pyarrow.parquet as pq
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.native.content import digest

    _, bootstrap, _ = bootstrap_fixture(tmp_path, monkeypatch)
    name = source.ASSET_PREFIX + 'fixtures/cabinets/../../textures/ceramic.png'
    asset = source.asset_path('/old/robocasa/models/assets/fixtures/cabinets/../../textures/ceramic.png', tmp_path)
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_bytes(b'fixed native texture')
    directory = tmp_path / '.local-data/source-replay/parent-reference'
    data = directory / 'data'
    episode = data / 'extras/episode_000000'
    episode.mkdir(parents=True)
    (data / 'data/chunk-000').mkdir(parents=True)
    actions = np.arange(24, dtype=np.float64).reshape(2, 12)
    column = pa.FixedSizeListArray.from_arrays(pa.array(actions.ravel()), 12)
    pq.write_table(pa.table({'action': column}), data / 'data/chunk-000/episode_000000.parquet')
    np.savez(episode / 'states.npz', states=np.zeros((2, 3), dtype=np.float64))
    (episode / 'ep_meta.json').write_text(json.dumps({'object_cfgs': []}))
    model = '<mujoco><asset><texture file="/old/robocasa/models/assets/fixtures/cabinets/../../textures/ceramic.png"/></asset></mujoco>'
    (episode / 'model.xml.gz').write_bytes(gzip.compress(model.encode(), mtime=0))
    index = source.build_index(data, tmp_path)
    assert name in {row['path'] for row in index['assets']}
    definition = dict(id='parent-reference', episode_count=1, source_index_sha256=digest(index),
                      semantic_assets_sha256=hashlib.sha256(bootstrap.read_bytes()).hexdigest())
    monkeypatch.setattr(source, 'definition', lambda _: definition)
    atomic_json(directory / 'manifest.json', dict(source=definition, index=index))
    result = source.source_identity('parent-reference', tmp_path, fresh=True)
    assert result['episodes'] == [{'key': 'episode_000000', 'steps': 2, 'state_width': 3}]
    before = asset.stat()
    asset.write_bytes(b'other native texture')
    os.utime(asset, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match='checksum differs'):
        source.source_identity('parent-reference', tmp_path, fresh=True)


@pytest.mark.parametrize('data,suffix', [
    (b'<!DOCTYPE mujoco [<!ENTITY x "region">]><mujoco/>', '.xml'),
    (b'<mujoco><include file="outside.xml"/></mujoco>', '.xml'),
    (b'<mujoco><extension><plugin plugin="x"/></extension></mujoco>', '.xml'),
    (b'!!python/object/apply:os.system ["false"]', '.yaml'),
    (b'[1, 2, 3]', '.yaml'),
])
def test_bootstrap_parsers_reject_executable_or_indirect_resources(tmp_path, monkeypatch, data, suffix):
    bootstrap_fixture(tmp_path, monkeypatch, data, suffix)
    with pytest.raises(ValueError):
        source.semantic_assets(tmp_path, fresh=True)


@pytest.mark.parametrize('bad', [
    '../outside.xml', '/outside.xml', source.ASSET_PREFIX+'fixtures/../outside.xml',
    source.ASSET_PREFIX+'fixtures//sink.xml', source.ASSET_PREFIX+'fixtures/sink.py',
])
def test_bootstrap_manifest_rejects_path_escape_and_wrong_file_type(tmp_path, monkeypatch, bad):
    import json
    _, manifest, _ = bootstrap_fixture(tmp_path, monkeypatch)
    value = json.loads(manifest.read_text())
    value['resources'][0]['path'] = bad
    manifest.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        source.semantic_assets(tmp_path, fresh=True)


def readback_fixture():
    rgb = np.zeros((4, 128, 128, 3), dtype=np.uint8)
    rgb[:, 0, 0, 0] = 255
    rgb[1:, 1, 1, 1] = 50
    arrays = dict(state__mujoco_flattened=np.column_stack([10+np.arange(4)*.05, np.arange(4)]),
                  state__native_success=np.array([False, True, False, True]),
                  state__native_done=np.zeros(4, dtype=bool), sim_time_ns=np.arange(4)*50000000,
                  obs__rgb_robot0_agentview_left=rgb.copy(), obs__rgb_robot0_eye_in_hand=rgb.copy())
    return arrays, dict(quality=dict(first_success_step=1))


def test_independent_readback_checks_actual_clock_flags_and_both_rgb():
    from scripts.validation.validate_robocasa_source_replay import audit_trajectory
    arrays, metadata = readback_fixture()
    assert audit_trajectory(arrays, metadata, 3) == 1
    arrays['state__mujoco_flattened'][2, 0] += .05
    with pytest.raises(ValueError, match='physical clock'):
        audit_trajectory(arrays, metadata, 3)
    arrays, metadata = readback_fixture()
    arrays['state__native_done'][2] = True
    with pytest.raises(ValueError, match='native success/done'):
        audit_trajectory(arrays, metadata, 3)
    arrays, metadata = readback_fixture()
    metadata['quality']['first_success_step'] = 3
    with pytest.raises(ValueError, match='First native success'):
        audit_trajectory(arrays, metadata, 3)
    arrays, metadata = readback_fixture()
    arrays['obs__rgb_robot0_eye_in_hand'][1:] = arrays['obs__rgb_robot0_eye_in_hand'][0]
    with pytest.raises(ValueError, match='RGB camera'):
        audit_trajectory(arrays, metadata, 3)
