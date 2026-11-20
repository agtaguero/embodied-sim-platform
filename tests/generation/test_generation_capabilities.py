"""Keep official scope, declared integrations and current admission distinct."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from local_platform.generation_control import capabilities as capability
from local_platform.generation import catalog

READY = {'state': 'ready', 'checked_at': '2026-11-10T00:00:00Z', 'stale': False, 'cached': False, 'refreshing': False, 'error': None}


def method(matrix, benchmark, route):
    row = next(row for row in matrix if row['id'] == benchmark)
    return next(item for item in row['methods'] if item['route'] == route)


def test_fixed_official_scope_includes_eval_only_and_debug_only_evidence():
    records = {item['id']: item for item in capability.load_audit()['benchmarks']}
    assert len(records) == 6
    assert all(item['status'] == 'not_provided' for item in records['robodojo']['methods'].values())
    assert records['simpler']['methods']['replay']['status'] == 'debug_only'
    assert 'GraspSingleDummy-v0' in records['simpler']['methods']['replay']['note']
    assert records['robotwin']['methods']['replay']['status'] == 'documented'
    assert records['libero']['methods']['expert']['status'] == 'not_found'
    assert all(len(source['sha256']) == 64 and '/blob/' in source['url']
               for record in records.values() for source in record['evidence'])


def test_task_bindings_are_metadata_only_and_preserve_mimicgen_scope(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Task binding discovery must not probe runtimes or assets')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(catalog, '_runtime', forbidden)
    monkeypatch.setattr(catalog, 'code_identity', forbidden)
    definitions = capability.declared_recipes()
    assert len({item['id'] for item in definitions}) == len(definitions)
    augmentation = [item for item in definitions if item['method'] == 'DEMO_AUGMENT']
    assert len(augmentation) == 120
    assert len({item['task_id'] for item in augmentation}) == 60
    assert all(item['benchmark_id'] == 'robocasa' for item in augmentation)
    matrix = capability.build_matrix(capability.load_audit(), definitions, {'items': [], 'catalog_status': READY})
    assert method(matrix, 'robotwin', 'expert')['integrated_task_count'] == 50
    assert method(matrix, 'robotwin', 'expert')['integrated_recipe_count'] == 100
    assert method(matrix, 'robotwin', 'replay')['integrated_recipe_count'] == 0
    assert method(matrix, 'libero', 'replay')['integrated_task_count'] == 130
    assert method(matrix, 'maniskill', 'expert')['integrated_recipe_count'] == 43
    assert all(item['verified_recipe_count'] == 0 for row in matrix for item in row['methods'])


def test_changed_version_lock_requires_new_official_audit(tmp_path):
    source = capability.ROOT
    path = Path('config/generation-workbench/native-methods.json')
    (tmp_path/path).parent.mkdir(parents=True)
    shutil.copyfile(source/path, tmp_path/path)
    raw = json.loads((source/path).read_text())
    for record in raw['benchmarks']:
        for lock in record['locks']:
            target = tmp_path/lock['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source/lock['path'], target)
    capability.load_audit(tmp_path)
    (tmp_path/'config/runtime-specs/robodojo/source.json').write_text('{}')
    with pytest.raises(ValueError, match='lock change: robodojo'):
        capability.load_audit(tmp_path)


def admitted_recipe():
    recipe = deepcopy(capability.declared_recipes()[0])
    recipe.update(available=True, identity_sha256='a'*64, validation_evidence={
        'identity_sha256': 'a'*64, 'status': 'passed', 'accepted_episodes': 1})
    return recipe


@pytest.mark.parametrize('changed', [{}, {'robot_id': 'different'}, {'provider': 'unknown'},
                                     {'control_mode': 'different'}, {'release': 'old'},
                                     {'sampling_preset': 'different'}])
def test_matching_evidence_cannot_qualify_a_different_declared_binding(changed):
    recipe = admitted_recipe()
    recipe.update(changed)
    matrix = capability.build_matrix(capability.load_audit(), capability.declared_recipes(), {'items':[recipe], 'catalog_status': READY})
    assert method(matrix, 'maniskill', 'expert')['verified_recipe_count'] == (0 if changed else 1)


def test_all_matching_bindings_mark_the_method_verified():
    recipe = admitted_recipe()
    declared = next(item for item in capability.declared_recipes() if item['id'] == recipe['id'])
    matrix = capability.build_matrix(capability.load_audit(), [declared], {'items':[recipe], 'catalog_status':READY})
    result = method(matrix, 'maniskill', 'expert')
    assert result['verification_state'] == 'verified'
    assert result['verified_recipe_count'] == result['integrated_recipe_count'] == 1


@pytest.mark.parametrize('status', [{'stale':True}, {'cached':True}, {'refreshing':True}, {'error':'refresh failed'}, {'state':'loading'}, {'checked_at':None}])
def test_historical_or_unchecked_snapshot_never_counts_as_currently_verified(status):
    matrix = capability.build_matrix(capability.load_audit(), capability.declared_recipes(), {
        'items':[admitted_recipe()], 'catalog_status':{**READY, **status}})
    result = method(matrix, 'maniskill', 'expert')
    assert result['verified_recipe_count'] == 0
    assert result['verification_state'] in {'stale','unknown'}


@pytest.mark.parametrize('evidence', [None, {}, {'status':'passed','accepted_episodes':0,'identity_sha256':'a'*64}, {'status':'passed','accepted_episodes':1,'identity_sha256':'b'*64}])
def test_available_flag_alone_is_not_current_verification(evidence):
    recipe = admitted_recipe(); recipe['validation_evidence'] = evidence
    assert capability.current_verification(recipe, READY) == 'unverified'


@pytest.mark.parametrize('changed', [{}, {'provider': 'unknown'}, {'release': 'old'}, {'sampling_preset': 'different'}])
def test_current_verification_survives_real_display_projection(changed):
    from local_platform.generation.catalog_snapshot import public_catalog
    from local_platform.generation_control.display import projection
    recipe = admitted_recipe()
    recipe.update(changed)
    projected = projection(public_catalog({'items': [recipe]}))
    assert 'validation_evidence' not in projected['items'][0]
    assert 'provider' not in projected['items'][0]
    matrix = capability.build_matrix(capability.load_audit(), capability.declared_recipes(), {**projected, 'catalog_status': READY})
    assert method(matrix, 'maniskill', 'expert')['verified_recipe_count'] == (0 if changed else 1)
    matrix = capability.build_matrix(capability.load_audit(), capability.declared_recipes(), {**projected, 'catalog_status': {**READY, 'stale': True}})
    assert method(matrix, 'maniskill', 'expert')['verified_recipe_count'] == 0
