#!/usr/bin/env python3
"""Rebind localized assets and explicitly defer prior MimicGen admission evidence.

The original manifest and capability gate are archived byte-for-byte. New asset
content must match the previous digest; no old native report is edited or reused
as proof that the relocated execution identity has been validated.
This historical migration refuses repositories that already split the current
admission index from the preserved historical gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.generation import robocasa_mimicgen_assets as assets
from local_platform.generation.acceptance import evidence_meets_minimum

GATE = Path('docs/validation/validation-generation-capabilities.json')
MIGRATION_ID = 'self-contained-runtime-20261103'
REASON = ('Runtime and native asset paths were localized. The user limited this migration '
          'to core validation; formal generation revalidation is pending. Historical '
          'accepted episode counts do not qualify the new execution identity.')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write_new(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def replace_file(path, expected, raw):
    if path.is_symlink() or path.read_bytes() != expected:
        raise ValueError(f'File changed during migration: {path}')
    temporary = path.with_name(path.name + '.localizing')
    write_new(temporary, raw)
    try:
        if path.read_bytes() != expected:
            raise ValueError(f'File changed during migration: {path}')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def pending_entries(gate, *, archive, archive_sha256, old_manifest, new_manifest):
    """Keep historical counters and report references, but revoke current admission."""
    value = json.loads(json.dumps(gate))
    affected = []
    for recipe_id, entry in value['recipes'].items():
        if not (recipe_id.startswith('robocasa.') and recipe_id.endswith('.mimicgen.v1')):
            continue
        if not evidence_meets_minimum(entry, official_mimicgen=True):
            raise ValueError(f'Expected previously admitted MimicGen recipe: {recipe_id}')
        previous_status = entry['status']
        entry['status'] = 'pending_revalidation'
        entry['accepted_episodes_scope'] = 'historical_before_runtime_migration'
        entry['revalidation'] = dict(
            migration_id=MIGRATION_ID, reason=REASON,
            validation_performed=False, previous_status=previous_status,
            previous_evidence_archive=str(archive),
            previous_evidence_archive_sha256=archive_sha256,
            previous_recipe_key=recipe_id,
            previous_asset_manifest_sha256=old_manifest,
            current_asset_manifest_sha256=new_manifest)
        affected.append(recipe_id)
    return value, affected


def migrate(runtime_root, code_root, record_dir, expected_sha256, *, execute=False,
            expected_bindings=42, expected_recipes=43, workers=4):
    runtime_root, code_root = Path(runtime_root).resolve(), Path(code_root).resolve()
    record_dir = Path(record_dir).absolute()
    if record_dir.exists():
        raise FileExistsError(f'Use a new migration record directory: {record_dir}')
    current_gate = code_root / 'config/generation/capability-gate.json'
    if current_gate.exists() or current_gate.is_symlink():
        raise ValueError('Historical localization is retired after the admission index split; '
                         'the historical capability gate must remain read-only')
    manifest = runtime_root / assets.MANIFEST
    original = manifest.read_bytes()
    if sha(original) != expected_sha256:
        raise ValueError('Original asset manifest differs from expected SHA256')
    old_summary = assets.identity(runtime_root, expected_manifest_sha256=expected_sha256, fresh=False)
    gate_path = code_root / GATE
    gate_raw = gate_path.read_bytes()
    gate = json.loads(gate_raw)
    if gate.get('schema_version') != 'generation-capability-evidence.v1':
        raise ValueError('Unexpected capability evidence schema')
    archive_gate = record_dir / 'capability-gate.before.json'
    _, recipe_ids = pending_entries(gate, archive=archive_gate, archive_sha256=sha(gate_raw),
                                    old_manifest=expected_sha256, new_manifest='pending')
    if len(recipe_ids) != expected_recipes:
        raise ValueError(f'Expected {expected_recipes} affected recipes, found {len(recipe_ids)}')
    candidates = list((code_root/'config/generation').glob('robocasa-mimicgen*.json'))
    candidates += list((code_root/'config/generation/robocasa-mimicgen-tasks').glob('*.json'))
    bindings = []
    pattern = re.compile(rb'("assets_manifest_sha256"\s*:\s*")([0-9a-f]{64})(")')
    for path in sorted(candidates):
        raw = path.read_bytes()
        matches = list(pattern.finditer(raw))
        if not matches:
            continue
        if len(matches) != 1 or matches[0].group(2).decode() != expected_sha256:
            raise ValueError(f'Unexpected existing manifest binding: {path}')
        bindings.append((path, raw))
    if len(bindings) != expected_bindings:
        raise ValueError(f'Expected {expected_bindings} definition bindings, found {len(bindings)}')
    report = dict(schema_version='robocasa-mimicgen-localization.v1', migration_id=MIGRATION_ID,
                  status='preview', runtime_root=str(runtime_root), code_root=str(code_root),
                  original_manifest_sha256=expected_sha256, original_content_digest=old_summary['content_digest'],
                  affected_recipe_ids=recipe_ids, definition_bindings=len(bindings),
                  full_generation_revalidation='deferred_by_user_scope', native_generation_started=False,
                  reason=REASON)
    if not execute:
        return report
    record_dir.mkdir(parents=True, exist_ok=False)
    write_new(record_dir/'assets-manifest.before.json', original)
    write_new(archive_gate, gate_raw)
    for path, raw in bindings:
        write_new(record_dir/'definitions.before'/path.relative_to(code_root), raw)
    if manifest.read_bytes() != original or gate_path.read_bytes() != gate_raw:
        raise ValueError('Live manifest or gate changed before migration')
    # prepare_manifest intentionally refuses replacement: preserve the original
    # first, then let the official full-read path create the new manifest.
    manifest.unlink()
    created_manifest = False
    written = []
    try:
        new_summary = assets.prepare_manifest(runtime_root, workers=workers)
        created_manifest = True
        new_raw = manifest.read_bytes()
        new_payload = json.loads(new_raw)
        if (new_summary['content_digest'] != old_summary['content_digest']
                or new_summary['file_count'] != old_summary['file_count']
                or new_summary['size_bytes'] != old_summary['size_bytes']):
            raise ValueError('Localized native asset content changed')
        for row in new_payload['files']:
            if runtime_root not in Path(row['resolved_path']).parents:
                raise ValueError('Localized asset manifest still references external files')
        if new_payload['links']:
            raise ValueError('Localized native asset trees must not retain symbolic links')
        new_sha = new_summary['manifest_sha256']
        updated_gate, _ = pending_entries(gate, archive=archive_gate, archive_sha256=sha(gate_raw),
                                         old_manifest=expected_sha256, new_manifest=new_sha)
        for path, raw in bindings:
            replacement = pattern.sub(lambda m: m.group(1) + new_sha.encode() + m.group(3), raw)
            replace_file(path, raw, replacement)
            written.append((path, replacement, raw))
        new_gate_raw = (json.dumps(updated_gate, indent=2, ensure_ascii=False)+'\n').encode()
        replace_file(gate_path, gate_raw, new_gate_raw)
        written.append((gate_path, new_gate_raw, gate_raw))
        report.update(status='completed_pending_revalidation', new_manifest=new_summary,
                      original_gate_sha256=sha(gate_raw), current_gate_sha256=sha(gate_path.read_bytes()),
                      previous_manifest_archive=str(record_dir/'assets-manifest.before.json'),
                      previous_gate_archive=str(archive_gate),
                      pending_recipe_count=len(recipe_ids), historical_counts_preserved=True,
                      other_recipe_entries_unchanged=all(updated_gate['recipes'][k] == v
                          for k, v in gate['recipes'].items() if k not in recipe_ids))
    except BaseException as exc:
        # Keep diagnostic output and restore only files this tool owns. Assets and
        # old native reports are untouched, so a failed migration remains explicit.
        restoration_errors = []
        if created_manifest:
            os.replace(manifest, record_dir/'assets-manifest.failed.json')
        if not manifest.exists():
            write_new(manifest, original)
        else:
            restoration_errors.append('Manifest appeared during preparation; preserved for manual review')
        for path, replacement, raw in reversed(written):
            try:
                replace_file(path, replacement, raw)
            except (ValueError, OSError) as restore_error:
                restoration_errors.append(str(restore_error))
        report.update(status='failed_requires_review' if restoration_errors else 'failed_restored_original_bindings',
                      error=str(exc), restoration_errors=restoration_errors)
        write_new(record_dir/'migration-result.json', (json.dumps(report, indent=2)+'\n').encode())
        raise
    write_new(record_dir/'migration-result.json', (json.dumps(report, indent=2)+'\n').encode())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-root', type=Path, required=True)
    parser.add_argument('--code-root', type=Path, default=ROOT)
    parser.add_argument('--record-dir', type=Path, required=True)
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    print(json.dumps(migrate(args.runtime_root, args.code_root, args.record_dir,
                             args.expected_sha256, execute=args.execute, workers=args.workers), indent=2))


if __name__ == '__main__':
    main()
