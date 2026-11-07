import importlib.util
import json
from pathlib import Path

import pytest

from local_platform.generation import robocasa_mimicgen_assets as assets
from local_platform.generation.dataset import canonical


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/dev/migrate_mimicgen_asset_layout.py'
SPEC = importlib.util.spec_from_file_location('mimicgen_layout', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


@pytest.fixture
def installation(tmp_path):
    root, code = tmp_path / 'runtime', tmp_path / 'code'
    for tree, relative in assets.TREES.items():
        path = root / relative / 'model.xml'
        path.parent.mkdir(parents=True)
        path.write_bytes(('<' + tree + '/>').encode())
    fresh = assets.prepare_manifest(root)
    manifest = root / assets.MANIFEST
    value = json.loads(manifest.read_bytes())
    for tree, relative in MODULE.OLD_TREES.items():
        value['trees'][tree] = dict(relative_path=relative, path=str(root / relative),
                                    resolved_path=str(root / relative))
    for row in value['files']:
        row['resolved_path'] = str(root / MODULE.OLD_TREES[row['tree']] / row['relative_path'])
    before = canonical(value)
    manifest.write_bytes(before)
    checksum = MODULE.sha(before)
    configs = [code / 'config/generation/robocasa-mimicgen.json',
               code / 'config/generation/robocasa-mimicgen-tasks/Cup.json']
    for path in configs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'runtime': {'assets_manifest_sha256': checksum}, 'unrelated': 5}, indent=4))
    gate = code / MODULE.GATE
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'schema_version': 'generation-capability-evidence.v1', 'recipes': {
        'robocasa.Cup.mimicgen.v1': dict(status='pending_revalidation', accepted_episodes=20,
            report='/historical/report.json', revalidation=dict(validation_performed=False, current_asset_manifest_sha256=checksum)),
        'robocasa.Drawer.mimicgen.v1': dict(status='pending_revalidation', accepted_episodes=1,
            revalidation=dict(validation_performed=False, current_asset_manifest_sha256=checksum)),
        'maniskill.untouched.v1': dict(status='passed', accepted_episodes=20)}} , indent=3))
    return dict(root=root, code=code, manifest=manifest, before=before, checksum=checksum,
                configs=configs, config_bytes=[p.read_bytes() for p in configs], gate=gate,
                gate_bytes=gate.read_bytes(), record=root / '.local-data/maintenance/test', fresh=fresh)


def migrate(f, **kwargs):
    return MODULE.migrate(f['root'], f['code'], f['record'], f['checksum'],
                          expected_bindings=2, expected_recipes=2, **kwargs)


def test_preview_validates_old_layout_without_reading_moved_asset_bytes(installation, monkeypatch):
    f = installation
    monkeypatch.setattr(assets, 'prepare_manifest', lambda *a, **k: pytest.fail('preview must not hash'))
    result = migrate(f)
    assert result['status'] == 'preview'
    assert not f['record'].exists()
    assert f['manifest'].read_bytes() == f['before']
    assert f['gate'].read_bytes() == f['gate_bytes']


def test_full_hash_rebinds_only_configs_and_preserves_pending_gate_bytes(installation, monkeypatch):
    f = installation
    calls = []
    original = assets._hash_file
    def hashed(root, row, stamp):
        calls.append((row['tree'], row['relative_path']))
        return original(root, row, stamp)
    monkeypatch.setattr(assets, '_hash_file', hashed)
    result = migrate(f, execute=True)
    assert len(calls) == 2
    assert result['status'] == 'completed_pending_revalidation'
    assert result['new_manifest']['content_digest'] == f['fresh']['content_digest']
    assert result['new_manifest_sha256'] == f['fresh']['manifest_sha256'] != f['checksum']
    assert (f['record'] / 'assets-manifest.before.json').read_bytes() == f['before']
    assert (f['record'] / 'capability-gate.before.json').read_bytes() == f['gate_bytes']
    assert f['gate'].read_bytes() == f['gate_bytes']
    assert result['native_generation_started'] is result['formal_revalidation_performed'] is result['gate_written'] is False
    for config, before in zip(f['configs'], f['config_bytes']):
        assert config.read_bytes() == before.replace(f['checksum'].encode(), f['fresh']['manifest_sha256'].encode())
    for binding in result['bindings']:
        assert binding['before_base64'] and binding['before_sha256'] and binding['after_sha256']


@pytest.mark.parametrize('change', ['noncanonical', 'outside_path', 'duplicate', 'wrong_total'])
def test_invalid_old_manifest_fails_before_any_write(installation, change):
    f = installation
    value = json.loads(f['before'])
    if change == 'outside_path':
        value['files'][0]['resolved_path'] = '/outside/model.xml'
    elif change == 'duplicate':
        value['files'].append(value['files'][0])
    elif change == 'wrong_total':
        value['file_count'] += 1
    raw = canonical(value) + (b'\n' if change == 'noncanonical' else b'')
    f['manifest'].write_bytes(raw)
    f['checksum'] = MODULE.sha(raw)
    with pytest.raises(ValueError, match='manifest'):
        migrate(f, execute=True)
    assert not f['record'].exists()
    assert f['manifest'].read_bytes() == raw


def test_admitted_gate_cannot_be_silently_downgraded(installation):
    f = installation
    value = json.loads(f['gate_bytes'])
    value['recipes']['robocasa.Cup.mimicgen.v1']['status'] = 'passed'
    f['gate'].write_bytes(canonical(value))
    with pytest.raises(ValueError, match='remain pending'):
        migrate(f, execute=True)
    assert not f['record'].exists()


def test_content_change_restores_manifest_and_all_bindings(installation):
    f = installation
    (f['root'] / assets.TREES['robocasa'] / 'model.xml').write_bytes(b'changed')
    with pytest.raises(ValueError, match='content or links changed'):
        migrate(f, execute=True)
    assert f['manifest'].read_bytes() == f['before']
    assert [p.read_bytes() for p in f['configs']] == f['config_bytes']
    assert f['gate'].read_bytes() == f['gate_bytes']
    assert json.loads((f['record'] / 'migration-result.json').read_bytes())['status'] == 'rolled_back_original_bindings'
    assert (f['record'] / 'assets-manifest.after.json').is_file()


def test_partial_binding_failure_restores_previous_writes(installation, monkeypatch):
    f = installation
    original = MODULE.replace
    failed = False
    def replacement(path, expected, raw):
        nonlocal failed
        if path == f['configs'][0] and not failed:
            failed = True
            raise OSError('simulated write failure')
        return original(path, expected, raw)
    monkeypatch.setattr(MODULE, 'replace', replacement)
    with pytest.raises(OSError, match='simulated'):
        migrate(f, execute=True)
    assert f['manifest'].read_bytes() == f['before']
    assert [p.read_bytes() for p in f['configs']] == f['config_bytes']
    assert f['gate'].read_bytes() == f['gate_bytes']


def test_manual_restore_is_reentrant_after_partial_restore(installation, monkeypatch):
    f = installation
    migrate(f, execute=True)
    original = MODULE.replace
    def interruption(path, expected, raw):
        if path == f['manifest']:
            raise OSError('simulated interruption before manifest restore')
        return original(path, expected, raw)
    monkeypatch.setattr(MODULE, 'replace', interruption)
    with pytest.raises(OSError, match='interruption'):
        MODULE.restore(f['record'])
    assert [p.read_bytes() for p in f['configs']] == f['config_bytes']
    monkeypatch.setattr(MODULE, 'replace', original)
    assert MODULE.restore(f['record'])['status'] == 'rolled_back_original_bindings'
    assert MODULE.restore(f['record'])['status'] == 'rolled_back_original_bindings'
    assert f['manifest'].read_bytes() == f['before']


def test_restore_preflight_preserves_new_changes_without_partial_rollback(installation):
    f = installation
    migrate(f, execute=True)
    before_restore = f['manifest'].read_bytes()
    first_config = f['configs'][0].read_bytes()
    f['configs'][1].write_bytes(b'new user change')
    with pytest.raises(ValueError, match='Definition changed'):
        MODULE.restore(f['record'])
    assert f['manifest'].read_bytes() == before_restore
    assert f['configs'][0].read_bytes() == first_config
    assert f['configs'][1].read_bytes() == b'new user change'


def test_unknown_manifest_after_interrupted_prepare_is_preserved(installation):
    f = installation
    migrate(f, execute=True)
    f['manifest'].write_bytes(b'foreign manifest')
    with pytest.raises(ValueError, match='Live manifest changed'):
        MODULE.restore(f['record'])
    assert f['manifest'].read_bytes() == b'foreign manifest'


def test_symlinked_metadata_and_overlapping_archive_are_rejected(installation):
    f = installation
    f['record'] = f['manifest'].parent / 'archive'
    with pytest.raises(ValueError, match='overlaps'):
        migrate(f, execute=True)
    original = f['configs'][0]
    external = original.with_suffix('.external')
    original.rename(external)
    original.symlink_to(external)
    with pytest.raises(ValueError, match='Symbolic link'):
        migrate(f)


def test_archive_cannot_escape_local_data_with_dotdot(installation):
    f = installation
    f['record'] = f['root'] / '.local-data/../foreign-record'
    with pytest.raises(ValueError):
        migrate(f, execute=True)
    assert not (f['root'] / 'foreign-record').exists()


def test_concurrent_gate_change_is_preserved_on_failure(installation, monkeypatch):
    f = installation
    original = assets.prepare_manifest
    def preparation(*args, **kwargs):
        result = original(*args, **kwargs)
        f['gate'].write_bytes(b'new external gate state')
        return result
    monkeypatch.setattr(assets, 'prepare_manifest', preparation)
    with pytest.raises(ValueError, match='gate changed'):
        migrate(f, execute=True)
    assert f['gate'].read_bytes() == b'new external gate state'
    assert f['manifest'].read_bytes() == f['before']
    assert [p.read_bytes() for p in f['configs']] == f['config_bytes']
