import importlib.util
import hashlib
import json
from pathlib import Path

import pytest

from local_platform import robocasa_assets as assets
from local_platform.generation.acceptance import admission_evidence_fields, evidence_meets_minimum
from local_platform.data_assets.dataset import canonical
from local_platform.generation import catalog, provider_registry
from tests.generation.runtime_layout_identity_baseline import BASELINE, retired_provider_identity


SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/dev/localize_robocasa_mimicgen_manifest.py'
SPEC = importlib.util.spec_from_file_location('localize_mimicgen_manifest', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


LOCALIZATION_RECORD = json.loads((SCRIPT.parents[2] /
    'docs/validation/validation-mimicgen-runtime-localization-20261103.json').read_text())
LAYOUT_ASSET_RECORD = json.loads((SCRIPT.parents[2] /
    'docs/validation/validation-runtime-layout-mimicgen-assets-20261107.json').read_text())
SYNTHESIS_INPUT_RECORD = json.loads((SCRIPT.parents[2] /
    'docs/validation/validation-native-synthesis-input-bindings-20261110.json').read_text())
WRITABLE_ASSETS_RECORD = json.loads((SCRIPT.parents[2] /
    'docs/validation/validation-native-synthesis-writable-assets-20261111.json').read_text())
BINDING_REPAIR_RECORD = json.loads((SCRIPT.parents[2] /
    'docs/validation/validation-mimicgen-binding-diagnosis-20261113.json').read_text())


@pytest.mark.parametrize('provider', sorted(LOCALIZATION_RECORD['provider_identities']))
def test_localization_identities_remain_historical_after_layout_migration(provider):
    record = LOCALIZATION_RECORD['provider_identities'][provider]
    assert retired_provider_identity(provider) == record['before']
    assert BASELINE['provider_identities'][provider] == record['after']
    assert provider_registry.code_identity(provider) != record['after']
    assert record['before'] != record['after']
    assert LAYOUT_ASSET_RECORD['asset_manifest']['previous_sha256'] == LOCALIZATION_RECORD['asset_manifest']['new_sha256']
    manifest_sha = LAYOUT_ASSET_RECORD['asset_manifest']['new_sha256']
    assert manifest_sha != LOCALIZATION_RECORD['asset_manifest']['new_sha256']
    assert SYNTHESIS_INPUT_RECORD['previous_asset_manifest_sha256'] == manifest_sha
    assert SYNTHESIS_INPUT_RECORD['native_acceptance'] is False
    assert SYNTHESIS_INPUT_RECORD['historical_acceptance_modified'] is False
    current_assets = WRITABLE_ASSETS_RECORD['assets']
    assert current_assets['old_manifest_sha256'] == SYNTHESIS_INPUT_RECORD['asset_manifest']['manifest_sha256']
    assert current_assets['new']['content_digest'] == SYNTHESIS_INPUT_RECORD['asset_manifest']['content_digest']
    assert WRITABLE_ASSETS_RECORD['native_acceptance'] is False
    assert WRITABLE_ASSETS_RECORD['input_rebinding']['historical_gate_untouched'] is True
    for name in record['bindings']:
        definition = json.loads((provider_registry.ROOT/name).read_text())
        binding = definition.get('runtime', definition)
        expected = current_assets['new']['manifest_sha256']
        if name == 'config/generation/robocasa-mimicgen-drawers.json':
            # This binding was explicitly reverified after the historical
            # migration. Keep both historical records immutable; require the
            # precise new pin instead of accepting either old or new values.
            repaired = BINDING_REPAIR_RECORD['asset_manifest_binding']
            assert repaired['previous_pin'] == expected
            assert repaired['asset_bytes_changed'] is False
            assert repaired['verified_current']['assets_verified'] is True
            expected = repaired['verified_current']['manifest_sha256']
        assert binding['assets_manifest_sha256'] == expected


def test_layout_asset_preparation_preserves_pending_gate_bytes():
    gate_raw = (provider_registry.ROOT / MODULE.GATE).read_bytes()
    gate = LAYOUT_ASSET_RECORD['capability_gate']
    assert hashlib.sha256(gate_raw).hexdigest() == gate['before_sha256'] == gate['after_sha256']
    assert gate['written'] is False
    assert LAYOUT_ASSET_RECORD['formal_generation_revalidation_performed'] is False
    current = json.loads(catalog.EVIDENCE_PATH.read_bytes())['recipes']
    affected = {key: row for key, row in current.items()
                if key.startswith('robocasa.') and key.endswith('.mimicgen.v1')}
    frozen = BASELINE['pending_mimicgen_gate_subset']
    assert len(affected) == frozen['recipe_count'] == 43
    assert hashlib.sha256(canonical(affected)).hexdigest() == frozen['canonical_sha256']


def test_localized_recipe_gate_preserves_history_without_current_admission():
    gate = json.loads((provider_registry.ROOT/MODULE.GATE).read_text())['recipes']
    affected = {key: row for key, row in gate.items()
                if key.startswith('robocasa.') and key.endswith('.mimicgen.v1')}
    assert len(affected) == LOCALIZATION_RECORD['current_admission']['affected_recipes'] == 43
    previous_providers = {row['before'] for row in LOCALIZATION_RECORD['provider_identities'].values()}
    for entry in affected.values():
        assert entry['status'] == 'pending_revalidation'
        assert entry['accepted_episodes_scope'] == 'historical_before_runtime_migration'
        assert entry['provider_code_sha256'] in previous_providers
        assert entry['revalidation']['previous_asset_manifest_sha256'] == LOCALIZATION_RECORD['asset_manifest']['old_sha256']
        assert entry['revalidation']['current_asset_manifest_sha256'] == LOCALIZATION_RECORD['asset_manifest']['new_sha256']
        assert entry['revalidation']['validation_performed'] is False
        assert not evidence_meets_minimum(entry, official_mimicgen=True)


@pytest.fixture
def relocated_assets(tmp_path):
    runtime = tmp_path/'runtime'
    code = tmp_path/'code'
    outside = tmp_path/'external.xml'
    outside.write_bytes(b'<mujoco/>')
    linked = runtime/assets.TREES['robocasa']/'objects/model.xml'
    linked.parent.mkdir(parents=True)
    linked.symlink_to(outside)
    suite = runtime/assets.TREES['robosuite']/'robot.xml'
    suite.parent.mkdir(parents=True)
    suite.write_bytes(b'<robot/>')
    summary = assets.prepare_manifest(runtime)
    manifest_raw = (runtime/assets.MANIFEST).read_bytes()
    linked.unlink()
    linked.write_bytes(outside.read_bytes())
    configs = [code/'config/generation/robocasa-mimicgen.json',
               code/'config/generation/robocasa-mimicgen-tasks/Cup.json']
    for path in configs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'runtime': {'assets_manifest_sha256': summary['manifest_sha256']}}))
    gate = {'schema_version': 'generation-capability-evidence.v1', 'recipes': {
        'robocasa.Cup.mimicgen.v1': {'status': 'passed', 'accepted_episodes': 20,
                                   'report': '/historical/report.json', 'identity_sha256': 'previous'},
        'robocasa.Drawer.mimicgen.v1': dict(accepted_episodes=1, identity_sha256='previous-partial',
                                          **admission_evidence_fields(1, shortfall_reason='candidate_budget')),
        'maniskill.unchanged.v1': {'status': 'passed', 'accepted_episodes': 20, 'identity_sha256': 'untouched'}}}
    gate_path = code/MODULE.GATE
    gate_path.parent.mkdir(parents=True)
    gate_path.write_text(json.dumps(gate, indent=4))
    return dict(runtime=runtime, code=code, record=tmp_path/'record', old=summary,
                raw=manifest_raw, linked=linked, configs=configs, gate=gate,
                gate_raw=gate_path.read_bytes())


def migrate(fixture, **kwargs):
    return MODULE.migrate(fixture['runtime'], fixture['code'], fixture['record'],
                          fixture['old']['manifest_sha256'], expected_bindings=2,
                          expected_recipes=2, **kwargs)


@pytest.mark.parametrize('execute', [False, True])
def test_retired_localization_refuses_split_gate_without_writes(relocated_assets, execute):
    f = relocated_assets
    current = f['code']/'config/generation/capability-gate.json'
    current.write_bytes(f['gate_raw'])
    protected = [current, f['code']/MODULE.GATE, f['runtime']/assets.MANIFEST, *f['configs']]
    before = {path: path.read_bytes() for path in protected}
    with pytest.raises(ValueError, match='historical capability gate must remain read-only'):
        migrate(f, execute=execute)
    assert not f['record'].exists()
    assert {path: path.read_bytes() for path in protected} == before


def test_localization_rehashes_content_archives_bytes_and_defers_admission(relocated_assets):
    f = relocated_assets
    result = migrate(f, execute=True)
    assert result['status'] == 'completed_pending_revalidation'
    assert result['new_manifest']['content_digest'] == f['old']['content_digest']
    assert result['new_manifest']['manifest_sha256'] != f['old']['manifest_sha256']
    assert (f['record']/'assets-manifest.before.json').read_bytes() == f['raw']
    assert (f['record']/'capability-gate.before.json').read_bytes() == f['gate_raw']
    for config in f['configs']:
        assert json.loads(config.read_text())['runtime']['assets_manifest_sha256'] == result['new_manifest']['manifest_sha256']
    gate = json.loads((f['code']/MODULE.GATE).read_text())
    assert gate['recipes']['maniskill.unchanged.v1'] == f['gate']['recipes']['maniskill.unchanged.v1']
    for key in result['affected_recipe_ids']:
        old, new = f['gate']['recipes'][key], gate['recipes'][key]
        assert new['status'] == 'pending_revalidation'
        assert new['accepted_episodes'] == old['accepted_episodes']
        assert new['revalidation']['previous_status'] == old['status']
        assert not evidence_meets_minimum(new, official_mimicgen=True)
    assert result['native_generation_started'] is False


def test_preview_does_not_change_manifest_bindings_or_gate(relocated_assets):
    f = relocated_assets
    result = migrate(f)
    assert result['status'] == 'preview'
    assert not f['record'].exists()
    assert (f['runtime']/assets.MANIFEST).read_bytes() == f['raw']
    assert (f['code']/MODULE.GATE).read_bytes() == f['gate_raw']


def test_content_change_restores_old_manifest_and_keeps_gate(relocated_assets):
    f = relocated_assets
    f['linked'].write_bytes(b'changed content')
    with pytest.raises(ValueError, match='content changed'):
        migrate(f, execute=True)
    assert (f['runtime']/assets.MANIFEST).read_bytes() == f['raw']
    assert (f['code']/MODULE.GATE).read_bytes() == f['gate_raw']
    assert (f['record']/'assets-manifest.failed.json').is_file()
    assert json.loads((f['record']/'migration-result.json').read_text())['status'] == 'failed_restored_original_bindings'


def test_conflicting_binding_fails_before_any_write(relocated_assets):
    f = relocated_assets
    f['configs'][0].write_text(json.dumps({'assets_manifest_sha256': '0'*64}))
    with pytest.raises(ValueError, match='Unexpected existing manifest binding'):
        migrate(f, execute=True)
    assert not f['record'].exists()
    assert (f['runtime']/assets.MANIFEST).read_bytes() == f['raw']


def test_pending_status_blocks_catalog_even_with_matching_identity(monkeypatch):
    from local_platform.generation import catalog, robocasa_mimicgen_runtime
    key = 'robocasa.PickPlaceCounterToSink.mimicgen.v1'
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {
        'available': True, 'reason': '', 'versions': {'mimicgen': 'fixed', 'robomimic': 'fixed'}, 'python': '/test/python'})
    monkeypatch.setattr(robocasa_mimicgen_runtime, 'execution_binding',
                        lambda *args: {'mimicgen_input': {'selected_episodes': [{}]*10}})
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    item = catalog.get_catalog(recipe_ids={key})['items'][0]
    evidence[key] = {'status': 'passed', 'identity_sha256': item['identity_sha256'], 'accepted_episodes': 20}
    assert catalog.get_catalog(recipe_ids={key})['items'][0]['available']
    evidence[key]['status'] = 'pending_revalidation'
    item = catalog.get_catalog(recipe_ids={key})['items'][0]
    assert not item['available']
    assert item['validation_status'] == 'dependencies_checked'
    assert item['validation_evidence'] is None
    assert 'validation_accepted_episodes' not in item
