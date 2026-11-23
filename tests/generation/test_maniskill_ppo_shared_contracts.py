"""PPO sharing preserves robot assets and rejects lookalike native controllers."""
from importlib import import_module
from pathlib import Path
import struct
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import native_ppo, native_ppo_ee
from local_platform.generation.maniskill_shared import ppo_assets
from tests.generation.ppo_native_types import native_controller_types as native_controller_types
from tests.generation.test_generation_ppo import controller_fixture
from tests.generation.test_generation_maniskill_ppo_stack import native_fixture as wristcam_fixture


@pytest.mark.parametrize('provider,mode,part', [
    ('joint', 'pd_joint_delta_pos', 'arm'), ('joint', 'pd_joint_delta_pos', 'gripper'),
    ('ee', 'pd_ee_delta_pos', 'arm'), ('ee', 'pd_ee_delta_pose', 'arm'),
    ('ee', 'pd_ee_delta_pose', 'gripper'),
    ('stack', 'pd_joint_delta_pos', 'arm'), ('stack', 'pd_ee_delta_pos', 'arm'),
    ('stack', 'pd_ee_delta_pose', 'gripper'),
    ('pusht', 'pd_joint_delta_pos', 'arm'), ('pusht', 'pd_ee_delta_pos', 'arm'),
    ('pusht', 'pd_ee_delta_pose', 'arm'), ('anymal_reach', 'pd_joint_delta_pos', 'body'),
    ('two_robot_pick', 'pd_joint_delta_pos', 'arm'), ('two_robot_pick', 'pd_joint_delta_pos', 'gripper'),
    ('two_robot_stack', 'pd_joint_delta_pos', 'arm'), ('two_robot_stack', 'pd_joint_delta_pos', 'gripper'),
])
def test_same_name_controller_cannot_pass_native_binding(tmp_path, provider, mode, part):
    if provider == 'joint':
        env, assets = controller_fixture(tmp_path)
        validate = lambda: native_ppo.validate_native(env, assets)
        components = env.agent.controller.controllers
    elif provider in {'ee', 'stack'}:
        env, assets = wristcam_fixture(mode)
        if provider == 'ee':
            env.agent.uid = 'panda'
            validate = lambda: native_ppo_ee.validate_native(env, assets, mode)
        else:
            module = import_module('local_platform.generation.native_ppo_stack')
            validate = lambda: module.validate_native(env, assets, mode)
        components = env.agent.controller.controllers
    else:
        tests = import_module('tests.generation.test_generation_ppo_' + provider)
        env, assets = tests.native_fixture(mode, tmp_path) if provider == 'pusht' else tests.native_fixture(tmp_path)
        validate = lambda: tests.validate_native(env, assets, mode)
        agent = env.unwrapped.agent if provider != 'pusht' else env.agent
        if provider.startswith('two_robot_'):
            agent = agent.agents[1]
        components = agent.controller.controllers
    validate()
    original = components[part]
    lookalike = type(type(original).__name__, (NS,), {'__module__': type(original).__module__})()
    lookalike.__dict__.update(original.__dict__)
    components[part] = lookalike
    with pytest.raises(ValueError):
        validate()


@pytest.mark.parametrize('module_name,expected_urdf', [
    ('native_ppo', 'panda_v2.urdf'), ('native_ppo_ee', 'panda_v2.urdf'),
    ('native_ppo_stack', 'panda_v3.urdf'),
])
def test_scene_verification_uses_the_selected_robot_urdf(tmp_path, module_name, expected_urdf):
    assets = import_module('local_platform.generation.' + module_name + '.assets')
    package = tmp_path / 'mani_skill'
    for relative in ppo_assets.ASSET_TREES.values():
        (package / relative).mkdir(parents=True)
    robot = package / ppo_assets.ASSET_TREES['panda']
    # Only the selected URDF is valid. Parsing the other Panda variant must fail.
    for filename in ('panda_v2.urdf', 'panda_v3.urdf'):
        (robot / filename).write_text('<robot />' if filename == expected_urdf else 'invalid XML')
    body = b'{}  '
    (package / ppo_assets.ASSET_TREES['table'] / 'table.glb').write_bytes(
        struct.pack('<4sII', b'glTF', 2, 20 + len(body)) + struct.pack('<II', len(body), 0x4E4F534A) + body)
    (package / ppo_assets.ASSET_TREES['ground'] / 'grid_texture.png').write_bytes(b'fixed texture')
    gpu = tmp_path / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so'
    gpu.parent.mkdir(parents=True)
    gpu.write_bytes(b'fixed GPU library')
    _, urdf, identity = ppo_assets.panda_scene_assets(tmp_path, package,
        asset_trees=ppo_assets.ASSET_TREES, urdf_name=assets.PARAMETERS['urdf_name'], fresh=True,
        file_identity=ppo_assets._file, regular=ppo_assets._regular)
    assert urdf.name == expected_urdf and identity['path'] == str(gpu)
    assert np.isfinite(identity['size_bytes'])


OFFICIAL_PPO_PROVIDERS = sorted(path.stem for path in
    (Path(__file__).resolve().parents[2] / 'local_platform/generation/providers').glob('maniskill_official_ppo*.json'))


@pytest.mark.parametrize("document", [None, "{", "{}", '{"horizon": true}', '{"horizon": 0}'])
def test_unreadable_ppo_horizon_blocks_plans_and_new_submissions(tmp_path, execution_capacity, monkeypatch, document):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.generation.maniskill_shared import profiles
    from local_platform.generation_control.api import mount_generation_api
    from local_platform.generation_control.service import GenerationService

    recipe = {"id": "meta", "available": True, "identity_sha256": "fixed", "method": "POLICY_ROLLOUT",
              "provider": "maniskill_official_ppo", "execution": {"python": sys.executable}}
    service = GenerationService(NS(directory=tmp_path / "state", compute_lock=execution_capacity),
                                lambda: {"items": [recipe], "coverage": []})
    app = FastAPI()
    mount_generation_api(app, service)
    request = {"recipe_id": "meta", "max_steps": 50}
    with TestClient(app, raise_server_exceptions=False) as client:
        original = client.post("/api/generation-plans", json=request).json()
        assert original["status"] == "READY"
        with monkeypatch.context() as patch:
            patch.setattr(profiles, "ROOT", tmp_path)
            profile = tmp_path / "config/generation/maniskill-ppo-profiles/native_ppo.json"
            profile.parent.mkdir(parents=True)
            if document is not None:
                profile.write_text(document)
            blocked = client.post("/api/generation-plans", json=request)
            assert blocked.status_code == 201
            assert blocked.json()["status"] == "BLOCKED" and "原生时域" in blocked.json()["reasons"][0]
            rejected = client.post("/api/generations", json={"plan_id": original["id"]})
            assert rejected.status_code == 409 and "原生时域" in rejected.json()["detail"]
            assert client.get("/api/generations").json()["items"] == []
        assert client.post("/api/generation-plans", json=request).json()["status"] == "READY"


@pytest.mark.parametrize('provider', OFFICIAL_PPO_PROVIDERS)
def test_plan_blocks_a_step_budget_shorter_than_the_native_ppo_horizon(provider, tmp_path, execution_capacity):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.generation.provider_registry import registration
    from local_platform.generation_control.api import mount_generation_api
    from local_platform.generation_control.service import GenerationService
    horizon = import_module('local_platform.generation.' + registration(provider)['module']).HORIZON
    recipe = {'id': 'unit-ppo', 'available': True, 'identity_sha256': 'fixed', 'method': 'POLICY_ROLLOUT',
              'provider': provider, 'execution': {'python': sys.executable}}
    service = GenerationService(NS(directory=tmp_path, compute_lock=execution_capacity),
                                lambda: {'items': [recipe], 'coverage': []})
    app = FastAPI()
    mount_generation_api(app, service)
    with TestClient(app) as client:
        response = client.post('/api/generation-plans', json={'recipe_id': 'unit-ppo', 'max_steps': horizon - 1})
        assert response.status_code == 201
        short = response.json()
        assert short['status'] == 'BLOCKED' and f'max_steps 不能少于 {horizon}' in short['reasons'][0]
        rejected = client.post('/api/generations', json={'plan_id': short['id']})
        assert rejected.status_code == 409 and not client.get('/api/generations').json()['items']
        adequate = client.post('/api/generation-plans', json={'recipe_id': 'unit-ppo', 'max_steps': horizon})
        assert adequate.status_code == 201 and adequate.json()['status'] == 'READY'


def test_legacy_ready_ppo_plan_cannot_queue_a_new_short_rollout(tmp_path, execution_capacity, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.generation_control import service as generation
    from local_platform.generation_control.api import mount_generation_api

    recipe = {'id': 'legacy-ppo', 'provider': 'maniskill_official_ppo', 'method': 'POLICY_ROLLOUT',
              'available': True, 'identity_sha256': 'fixed', 'execution': {'python': sys.executable}}
    service = generation.GenerationService(NS(directory=tmp_path, compute_lock=execution_capacity),
                                           lambda: {'items': [recipe], 'coverage': []})
    app = FastAPI()
    mount_generation_api(app, service)
    with TestClient(app) as client:
        request = {'recipe_id': recipe['id'], 'max_steps': 1}
        used_key = {'Idempotency-Key': 'historical-submission'}
        # Old versions persisted a correctly signed READY plan without a horizon check.
        with monkeypatch.context() as historical:
            historical.setattr(generation, '_official_ppo_horizon', lambda recipe: None)
            pending = client.post('/api/generation-plans', json=request).json()
            used = client.post('/api/generation-plans', json=request).json()
            assert pending['status'] == used['status'] == 'READY'
            enqueued = client.post('/api/generations', json={'plan_id': used['id']}, headers=used_key)
            assert enqueued.status_code == 202

        original = client.post('/api/generations', json={'plan_id': used['id']}, headers=used_key)
        assert original.status_code == 202 and original.json()['id'] == enqueued.json()['id']
        rejected = client.post('/api/generations', json={'plan_id': pending['id']},
                               headers={'Idempotency-Key': 'new-submission'})
        assert rejected.status_code == 409 and 'max_steps 不能少于 50' in rejected.json()['detail']
        assert service.plan(pending['id']) == pending
        assert len(client.get('/api/generations').json()['items']) == 1
        ready = client.post('/api/generation-plans', json={**request, 'max_steps': 50})
        assert ready.status_code == 201 and ready.json()['status'] == 'READY'
        accepted = client.post('/api/generations', json={'plan_id': ready.json()['id']})
        assert accepted.status_code == 202 and len(client.get('/api/generations').json()['items']) == 2
