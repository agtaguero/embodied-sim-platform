"""Per-task official MimicGen admission, source ownership and publication contracts."""
import copy
import functools
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

from local_platform.generation import catalog
from local_platform.generation_control import service as service_module
from local_platform.generation import robocasa_mimicgen_tasks_runtime as runtime
from local_platform.generation import robocasa_mimicgen_tasks_lineage as lineage
from local_platform.data_assets.dataset import atomic_json, read_episode, write_episode
from local_platform.generation_control.service import GenerationService
from tests.generation.test_robocasa_mimicgen_tasks_lineage import bound_plan, episode
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity

pytestmark = pytest.mark.usefixtures("robocasa_mimicgen_tasks_lineage_frozen_bindings")


@pytest.fixture(scope="module")
def admission_provider_identities():
    # These cases vary evidence, never source files. Compute real provider
    # identities once; source-mutation tests keep their independent fresh reads.
    return functools.lru_cache(maxsize=None)(catalog.code_identity)


@pytest.fixture(params=['CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven', 'TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine'])
def drawer(request, tmp_path, monkeypatch, execution_capacity):
    spec = bound_plan(request.param)
    recipe = spec['recipe']
    recipe.update(available=True, release='1.0.0', identity_sha256='unit-identity',
                  execution=dict(python=sys.executable, **spec['execution']))
    monkeypatch.setattr(service_module, 'code_identity', lambda: 'unit-worker')
    manager = SimpleNamespace(directory=tmp_path/'data', compute_lock=execution_capacity)
    service = GenerationService(manager, lambda: [copy.deepcopy(recipe)])
    return service, recipe


def plan(drawer, **changes):
    service, recipe = drawer
    return service.create_plan(dict(recipe_id=recipe['id'], target_episodes=1,
                                    max_candidates=20, seed=42, **changes))


def test_task_binding_official_pool_routes_without_published_source(drawer):
    ready = plan(drawer)
    assert ready['status'] == 'READY' and 'source' not in ready
    assert ready['request']['max_candidates'] == 20
    with pytest.raises(HTTPException) as error:
        plan(drawer, source_dataset_id='user-data')
    assert error.value.status_code == 422
    drawer[1]['source_kind'] = 'dataset'
    assert plan(drawer)['status'] == 'BLOCKED'


def test_task_binding_pool_split_checked_at_plan_and_submit(drawer):
    service, _ = drawer
    ready = plan(drawer)
    families = lineage.families(ready)
    # Even an input not selected by a particular output owns its dataset split.
    owner = families['source_families']['episode_000009']
    atomic_json(service.root/'source-families.json', {owner: 'DEV'})
    assert plan(drawer)['status'] == 'BLOCKED'
    with pytest.raises(HTTPException) as error:
        service.submit(ready['id'])
    assert error.value.status_code == 409
    assert service.list_jobs()['items'] == []


def test_task_binding_cross_task_source_binding_blocks_plan(drawer):
    recipe = drawer[1]
    recipe['execution']['mimicgen_input']['task_id'] = 'OpenDrawer'
    assert plan(drawer)['status'] == 'BLOCKED'


@pytest.mark.parametrize('forged', [False, True])
def test_task_binding_publication_checks_actual_source_keys_and_reserves_whole_pool(drawer, forged):
    service, _ = drawer
    ready = plan(drawer)
    job = service.submit(ready['id'])
    directory = service._job_dir(job['id'])
    arrays = dict(obs__qpos=np.zeros((4,2)), command__environment_action=np.ones((3,2)),
                  rewards=np.ones(3), terminated=np.array([False,False,True]),
                  truncated=np.zeros(3,bool), sim_time_ns=np.array([0,10,20,30],np.int64))
    metadata = episode(ready)
    metadata.update(source_family_id='worker-family', profile={'command_fields':{'environment_action':{'units':'normalized'}}})
    metadata['quality'].update(accepted=True, native_success=True)
    if forged: metadata['provenance']['source_demo_keys'][0] = 'demo_0'
    path = write_episode(directory,'candidate-000000',arrays,metadata)
    atomic_json(directory/'candidates.json',[dict(candidate_id='candidate-000000',index=0,seed=42,status='accepted',episode_path=path)])
    if forged:
        with pytest.raises(ValueError): service._publish_job(job['id'],ready)
        assert not service.list_datasets()['items']
        return
    published = service._publish_job(job['id'],ready)
    families = lineage.families(ready)
    assert published['status']=='READY'
    result,_=read_episode(service.dataset_directory(published['id']),published['episodes'][0]['path'])
    assert result['source_family_id']==families['pool_family']
    owners=[families['pool_family'],*families['source_families'].values()]
    assert all(service._families()[owner]=='TRAIN' for owner in owners)
    assert plan(drawer,split='DEV')['status']=='BLOCKED'


@pytest.mark.parametrize('selected,sibling', [
    ('OpenFridgeDrawer', 'CloseFridgeDrawer'),
    ('OpenMicrowave', 'CloseMicrowave'),
    ('CloseMicrowave', 'OpenMicrowave'),
    ('OpenStandMixerHead', 'CloseStandMixerHead'),
    ('CloseStandMixerHead', 'OpenStandMixerHead'),
    ('OpenElectricKettleLid', 'CloseElectricKettleLid'),
    ('CloseElectricKettleLid', 'OpenElectricKettleLid'),
    ('TurnOnElectricKettle', 'OpenElectricKettleLid'),
    ('OpenElectricKettleLid', 'TurnOnElectricKettle'),
    ('TurnOnSinkFaucet', 'TurnOffSinkFaucet'),
    ('TurnOffSinkFaucet', 'TurnOnSinkFaucet'),
    ('AdjustWaterTemperature', 'TurnSinkSpout'),
    ('TurnSinkSpout', 'AdjustWaterTemperature'),
    ('AdjustWaterTemperature', 'TurnOnSinkFaucet'),
    ('TurnSinkSpout', 'TurnOffSinkFaucet'),
    ('TurnOnMicrowave', 'TurnOffMicrowave'),
    ('TurnOffMicrowave', 'TurnOnMicrowave'),
    ('TurnOnStove', 'TurnOffStove'),
    ('TurnOffStove', 'TurnOnStove'),
    ('PreheatOven', 'TurnOnStove'),
    ('PreheatOven', 'OpenOven'),
    ('TurnOnToaster', 'PreheatOven'),
    ('TurnOnToaster', 'TurnSinkSpout'),
    ('AdjustToasterOvenTemperature', 'TurnOnToasterOven'),
    ('TurnOnToasterOven', 'AdjustToasterOvenTemperature'),
    ('AdjustToasterOvenTemperature', 'SlideToasterOvenRack'),
    ('TurnOnToasterOven', 'TurnOnToaster'),
    ('OpenBlenderLid', 'CloseBlenderLid'),
    ('CloseBlenderLid', 'OpenBlenderLid'),
    ('TurnOnBlender', 'OpenBlenderLid'),
    ('OpenBlenderLid', 'TurnOnBlender'),
    ('CoffeeServeMug', 'CoffeeSetupMug'),
    ('CoffeeSetupMug', 'StartCoffeeMachine'),
    ('StartCoffeeMachine', 'CoffeeServeMug'),
])
def test_task_binding_catalog_requires_current_evidence_independently(
        monkeypatch, selected, sibling, admission_provider_identities):
    monkeypatch.setattr(catalog, 'code_identity', admission_provider_identities)
    keys={f'robocasa.{task}.mimicgen.v1' for task in ('CloseFridgeDrawer','OpenFridgeDrawer','SlideDishwasherRack','SlideOvenRack','SlideToasterOvenRack','OpenOven','CloseOven','OpenToasterOvenDoor','CloseToasterOvenDoor','OpenDishwasher','CloseDishwasher','OpenMicrowave','CloseMicrowave','OpenStandMixerHead','CloseStandMixerHead','OpenElectricKettleLid','CloseElectricKettleLid','TurnOnElectricKettle','TurnOnSinkFaucet','TurnOffSinkFaucet','AdjustWaterTemperature','TurnSinkSpout','TurnOnToaster','AdjustToasterOvenTemperature','TurnOnToasterOven','TurnOnMicrowave','TurnOffMicrowave','TurnOnStove','TurnOffStove','PreheatOven','OpenBlenderLid','CloseBlenderLid','TurnOnBlender','CoffeeServeMug','CoffeeSetupMug','StartCoffeeMachine')}
    monkeypatch.setattr(catalog,'_runtime',lambda *a:{'available':True,'reason':'','versions':{'mimicgen':'fixed','robomimic':'fixed'},'python':'/test/python'})
    monkeypatch.setattr(runtime,'execution_binding',lambda root,task:{'task_id':task,'mimicgen_input':{'selected_episodes':[{}]*10}})
    evidence={}
    monkeypatch.setattr(catalog,'_evidence',lambda:evidence)
    def items():return {v['task_id']:v for v in catalog.get_catalog(recipe_ids=keys)['items']}
    initial=items()
    assert not any(v['available'] for v in initial.values())
    for task,item in initial.items():
        evidence[item['id']]={'status':'passed','identity_sha256':item['identity_sha256'],'accepted_episodes':10 if task!=selected else 9}
    current=items()
    assert current[sibling]['available'] and not current[selected]['available']
    assert all(v['source_episode_count']==10 for v in current.values())
    selected_evidence=evidence[current[selected]['id']]
    selected_evidence['accepted_episodes']=10
    assert all(v['available'] for v in items().values())
    from local_platform.generation.acceptance import admission_evidence_fields
    selected_evidence.update(accepted_episodes=1,
        **admission_evidence_fields(1, shortfall_reason='candidate_budget'))
    assert items()[selected]['available']
    assert items()[selected]['validation_status']=='validated_partial'
    selected_evidence['accepted_episodes']=0
    assert not items()[selected]['available'] and items()[sibling]['available']
    selected_evidence.update(accepted_episodes=1, identity_sha256=current[sibling]['identity_sha256'])
    assert not items()[selected]['available']


def test_g1_frozen_provider_identity_is_retired_after_layout_migration():
    # G1's historical gate used this closure before the declared asset binding migration.
    assert retired_provider_identity('robocasa_mimicgen')=='4d252267e911ee91bf913b1cc19f013591fa1e737cfd928e8d38778c33904554'


def test_g21_frozen_provider_identity_is_retired_after_layout_migration():
    assert retired_provider_identity('robocasa_mimicgen_drawers')=='14db0cc13de63df57628f650420b214ba009adbba873074c127cbcd06a5b93fa'


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_close_fridge_drawer', 'e8fd97e1e233acaa08704e4c7bab9ad9db5320906b20a4429be971821a2bd846'),
    ('robocasa_mimicgen_open_fridge_drawer', 'ce3324f80d795f02deeecb1ded269a62f849f76e2157e79bad8d88d249821801'),
    ('robocasa_mimicgen_slide_dishwasher_rack', 'a514325b1464609408ea52ca4957c3a85974587292e6c0af86c83d4b71f791f7'),
])
def test_g22_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


def test_unknown_official_augmentation_cannot_inherit_task_route():
    recipe={'provider':'robocasa_mimicgen_unregistered', 'method':'DEMO_AUGMENT', 'source_kind':'official'}
    assert service_module._official_mimicgen_lineage(recipe) is None


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_slide_oven_rack', 'c632c29f24607ab81fec6958e2a7159f9c0d9d123167f5af87b6b51ab89da634'),
    ('robocasa_mimicgen_slide_toaster_oven_rack', 'f3b396ec3c6bd37223a67f8997b13b49a570730f0b9b389ca80af10f04d5a618'),
])
def test_g23_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_oven', 'b26d378edbcbf7722aadd96db48bb986219ce618eac3f666c5ebb5530caa20a0'),
    ('robocasa_mimicgen_close_oven', 'd63a8b6b63a73f19c277bc5417b4802bc5efb6c70ad9438ec7f5495ea2ccea7d'),
])
def test_g24_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_toaster_oven_door', 'a6f603de6f3ad67d0da352f3a95242bb01343c46cbb634ea35588b582e8d761f'),
    ('robocasa_mimicgen_close_toaster_oven_door', '44c34a516a34b16542a9aec7dcf723cb09f2d929147675accf4e8f5a8e297832'),
])
def test_g25_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_dishwasher', '4943d4b5926223a449477ac992e82b4d79627e3a007b18452d04e4b9109ac444'),
    ('robocasa_mimicgen_close_dishwasher', 'fd14471d48c0717e5b9486ed92e24f52e0c1dbcf8ea467bedcfccdc123a15352'),
])
def test_g26_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_microwave', '9fe188bedb3249cf9a48f2abc7daa434f86879a570bb1456bf3d4c6e0db0a18b'),
    ('robocasa_mimicgen_close_microwave', '22b224eff236b1e79d5e043ff61d2f984781e2d3a108b58ad48d914413fd4f04'),
])
def test_g27_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_stand_mixer_head', 'df09b6b71e3138dd0618bdfb0c02e2974b2143dc15fdf6bb1521ca54d0cc4bca'),
    ('robocasa_mimicgen_close_stand_mixer_head', '508c06bbf01b80206ac3483a2b8e04ca95e9fad2d737e78870f4fc15805f10ff'),
])
def test_g28_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_electric_kettle_lid', '1d37bc98a4788ac91d66c8e5d4a72ef16adf7f5e2872c69ee0b6661180f25491'),
    ('robocasa_mimicgen_close_electric_kettle_lid', '2696f526a350727657c42d99ce5eb90e7e400991dacdc0f05f4cc411865c8cef'),
])
def test_g29_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


def test_g210_frozen_provider_identity_is_retired_after_layout_migration():
    assert retired_provider_identity('robocasa_mimicgen_turn_on_electric_kettle') == (
        '9131ebdd6ce40ad41a21e7b8f26224fda4dde5efa9c94d5f70afeff5a33b9cdb')


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_turn_on_sink_faucet', 'd2675d0933ae509a34f03ff89b34ec64cdddb418bf82535739eac22abad8b5d8'),
    ('robocasa_mimicgen_turn_off_sink_faucet', '62e3e69e92d3f420bc688398e0a650607f3129621dd9727ee397f4a56fefcfd7'),
])
def test_g211_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_turn_on_microwave', '7ae65152416f37f4778cb25c625cd0140885151b91fd2da99593ec4a2754bf93'),
    ('robocasa_mimicgen_turn_off_microwave', 'c43bbfafc7f318c950c8f8eb507fcec3b76c44a3d02bdd5bd1e1ca866b99b0ce'),
])
def test_g212_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_turn_on_stove', '345661da41beba38d8613322cc9a4efbe2f9c275da93ad3cec6112a6031231a6'),
    ('robocasa_mimicgen_turn_off_stove', '7a8b4f34bbee5255937a80f06543203594c42a275635a5af39e6c5bf82f68501'),
])
def test_g213_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_open_blender_lid', '798d7c848654f3f5db16142effb0eb37913d7634387d2fbfd656b3136491feaf'),
    ('robocasa_mimicgen_close_blender_lid', '200c34020514bf57532a138b0c6d1b7c51edde52cefc2c61f0958af95fbef3e7'),
])
def test_g214_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected


def test_g215_frozen_provider_identity_is_retired_after_layout_migration():
    assert retired_provider_identity('robocasa_mimicgen_turn_on_blender') == (
        '3e94ad74bbdf499f7401e02e5e2c8be595abe9d35d7e0a0ba026165a630aa9c4')


@pytest.mark.parametrize('provider,expected', [
    ('robocasa_mimicgen_coffee_serve_mug', '3a7b5f6fcc6d13c3989dfca832e9f2f6bf4a54a73675225898cd87ae72519990'),
    ('robocasa_mimicgen_coffee_setup_mug', '6c6f1b5ca0e6777a4a41d9c0fdff9d330caf015b77c81ab2662113ba4f1d9410'),
    ('robocasa_mimicgen_start_coffee_machine', '831a9408db56c474fb8e0c96cc8d051abd586eeffd85b328abae0bf2619c1cf0'),
])
def test_g216_frozen_provider_identity_is_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected
