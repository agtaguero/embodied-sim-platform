import importlib.util
import json
from pathlib import Path
import re

import pytest

from local_platform.generation import robocasa_mimicgen_assets as assets
from local_platform.generation.acceptance import admission_evidence_fields, evidence_meets_minimum
from local_platform.generation import provider_registry


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/dev/localize_robocasa_mimicgen_manifest.py'
SPEC = importlib.util.spec_from_file_location('localize_mimicgen_manifest', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


LOCALIZATION_RECORD = json.loads((SCRIPT.parents[2] /
    'docs/validation/validation-mimicgen-runtime-localization-20261103.json').read_text())


@pytest.fixture
def historical_provider_identity(tmp_path):
    """Replay only the declared asset binding, preserving all algorithm guards.

    Legacy constants describe the original source closure. Build a separate
    ordinary-file view of the provider's registered dependencies and restore the
    old manifest field there; never rewrite current source or historical reports.
    Non-MimicGen providers receive an unchanged copy and keep their original test.
    """
    root = provider_registry.ROOT
    before = LOCALIZATION_RECORD['asset_manifest']['old_sha256'].encode()
    after = LOCALIZATION_RECORD['asset_manifest']['new_sha256'].encode()
    pattern = re.compile(rb'("assets_manifest_sha256"\s*:\s*")([0-9a-f]{64})(")')

    def identity(provider):
        registration = provider_registry.registration(provider)
        registration_path = f'local_platform/generation/providers/{provider}.json'
        module_path = root/'local_platform/generation'/registration['module']
        if not module_path.is_dir():
            module_path = module_path.with_suffix('.py')
        dependencies = [root/registration_path, module_path]
        dependencies += [root/name for name in (*provider_registry.COMMON_SOURCES, *registration['sources'])]
        files = set()
        for dependency in dependencies:
            files.update(provider_registry._files(dependency))
        view = tmp_path/provider
        changed = []
        for path in sorted(files):
            relative = path.relative_to(root)
            raw = path.read_bytes()
            if relative.parts[:2] == ('config', 'generation'):
                matches = list(pattern.finditer(raw))
                if matches:
                    assert provider.startswith('robocasa_mimicgen')
                    assert all(match.group(2) == after for match in matches)
                    raw = pattern.sub(lambda match: match.group(1)+before+match.group(3), raw)
                    changed.append(relative.as_posix())
            target = view/relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        historical = provider_registry.code_identity(provider, view)
        current = provider_registry.code_identity(provider)
        if provider.startswith('robocasa_mimicgen'):
            # G1 has one binding; later providers also declare the G1 binding
            # alongside their own drawer/task definition in the dependency set.
            assert len(changed) == (1 if provider == 'robocasa_mimicgen' else 2)
            assert all(name.startswith('config/generation/robocasa-mimicgen') for name in changed)
            assert current != historical
        else:
            assert not changed
            assert current == historical
        return historical

    return identity


@pytest.mark.parametrize('provider', sorted(LOCALIZATION_RECORD['provider_identities']))
def test_current_provider_identity_matches_declared_localization(provider, historical_provider_identity):
    record = LOCALIZATION_RECORD['provider_identities'][provider]
    assert historical_provider_identity(provider) == record['before']
    assert provider_registry.code_identity(provider) == record['after']
    assert record['before'] != record['after']
    manifest_sha = LOCALIZATION_RECORD['asset_manifest']['new_sha256']
    for name in record['bindings']:
        definition = json.loads((provider_registry.ROOT/name).read_text())
        binding = definition.get('runtime', definition)
        assert binding['assets_manifest_sha256'] == manifest_sha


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
