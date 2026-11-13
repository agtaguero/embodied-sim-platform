"""CPU fixtures for actual Panda asset bytes and catalog/worker binding."""
from copy import deepcopy
import json
import os
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

from local_platform.generation import catalog, native_maniskill, native_maniskill_assets as assets


@pytest.fixture
def package(tmp_path):
    root = tmp_path / 'mani_skill'
    for name in assets.TREES:
        (root/name).mkdir(parents=True)
    robot = root/assets.TREES[0]
    (robot/'mesh.stl').write_bytes(b'controlled fixture geometry')
    for name in set(assets.URDFS.values()):
        (robot/name).write_text('<robot><link name="link"><visual><geometry><mesh filename="mesh.stl"/></geometry></visual></link></robot>')
    payload = json.dumps({'asset':{'version':'2.0'}}).encode()
    payload += b' ' * (-len(payload)%4)
    (root/assets.TREES[1]/'table.glb').write_bytes(struct.pack('<III',0x46546C67,2,20+len(payload))+struct.pack('<II',len(payload),0x4E4F534A)+payload)
    (root/assets.TREES[2]/'grid_texture.png').write_bytes(b'fixture texture')
    return root


@pytest.mark.parametrize('robot', ['panda','panda_wristcam','panda_stick'])
def test_asset_byte_change_invalidates_identity_even_with_identical_stat_hint(package, monkeypatch, robot):
    monkeypatch.setattr(assets, '_stamp', lambda value: 'unchanged-hint')
    before = assets.asset_identity(package/'assets',robot)
    path=package/assets.TREES[0]/'mesh.stl'
    timestamps=path.stat();path.write_bytes(b'altered fixture geometry   ')
    os.utime(path,ns=(timestamps.st_atime_ns,timestamps.st_mtime_ns))
    after=assets.asset_identity(package/'assets',robot)
    assert before != after
    with pytest.raises(ValueError,match='differ from frozen'):
        assets.verify_assets(before,package/'assets',robot)


@pytest.mark.parametrize('change',['missing','symlink','escape','new-file'])
def test_asset_closure_and_inventory_changes_cannot_reuse_old_identity(package, change):
    expected=assets.asset_identity(package/'assets','panda')
    mesh=package/assets.TREES[0]/'mesh.stl'
    if change=='missing':mesh.unlink()
    elif change=='symlink':
        external=package.parent/'outside.stl';external.write_bytes(mesh.read_bytes())
        mesh.unlink();mesh.symlink_to(external)
    elif change=='escape':
        external=package/'outside.stl';external.write_bytes(b'outside')
        (package/assets.TREES[0]/'panda_v2.urdf').write_text('<robot><mesh filename="../../../outside.stl"/></robot>')
    else:(mesh.parent/'new.stl').write_bytes(b'new')
    with pytest.raises((ValueError,OSError)):
        assets.verify_assets(expected,package/'assets','panda')


def test_catalog_old_evidence_fails_after_table_bytes_change(package, monkeypatch):
    runtime={'python':'/fixture/python','python_version':'3.12','versions':{'mani-skill':'3.0.1'},
             'available':True,'reason':'','maniskill_package_asset_root':str(package/'assets')}
    monkeypatch.setattr(catalog,'_runtime',lambda *args:deepcopy(runtime))
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill,'missing_assets',lambda *args:[])
    evidence={};monkeypatch.setattr(catalog,'_evidence',lambda:evidence)
    recipe='maniskill.PickCube-v1.script.v1'
    first=catalog.get_catalog(recipe_ids=[recipe])['items'][0]
    evidence[recipe]={'status':'passed','identity_sha256':first['identity_sha256'],'accepted_episodes':1}
    assert catalog.get_catalog(recipe_ids=[recipe])['items'][0]['available']
    texture=package/assets.TREES[2]/'grid_texture.png';texture.write_bytes(b'changed texture')
    updated=catalog.get_catalog(recipe_ids=[recipe])['items'][0]
    assert updated['identity_sha256']!=first['identity_sha256']
    assert not updated['available'] and updated['validation_evidence'] is None


def test_worker_checks_current_package_assets_before_loading_simulator(package, monkeypatch):
    expected=assets.asset_identity(package/'assets','panda')
    monkeypatch.setattr(native_maniskill.importlib.metadata,'version',lambda name:'3.0.1')
    monkeypatch.setattr(native_maniskill.importlib.metadata,'distribution',lambda name:SimpleNamespace(locate_file=lambda path:package/'assets'))
    (package/assets.TREES[2]/'grid_texture.png').write_bytes(b'changed texture')
    spec={'recipe':{'task_id':'PickCube-v1','method':'SCRIPT_PLANNER','control_mode':'pd_joint_pos','robot_id':'panda'},
          'request':{},'execution':{'panda_expert_assets':expected}}
    with pytest.raises(ValueError,match='differ from frozen'):
        native_maniskill.generate(spec,package.parent/'output',lambda *a,**k:None)
    assert not (package.parent/'output').exists()
