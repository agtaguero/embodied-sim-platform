#!/usr/bin/env python3
"""Rehash the 2026-11-07 asset layout without changing pending admission evidence.

Preview is read-only. Execution archives the original bytes, fully hashes the new
asset trees with prepare_manifest, and updates only current definition bindings.
Stop generation and configuration writers first. Keep the record for rollback;
rollback refuses to overwrite any bytes other than its own recorded versions.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.generation import robocasa_mimicgen_assets as assets
from local_platform.generation.dataset import canonical, digest

OLD_TREES = {
    'robocasa': '.runtimes/robocasa-source/robocasa/models/assets',
    'robosuite': '.runtimes/robocasa-robosuite-source/robosuite/models/assets',
}
GATE = Path('docs/validation/validation-generation-capabilities.json')
MIGRATION_ID = 'runtime-layout-20261107'
PATTERN = re.compile(rb'("assets_manifest_sha256"\s*:\s*")([0-9a-f]{64})(")')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def safe_path(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError(f'Symbolic link in metadata path: {path}')


def write_new(path, raw):
    safe_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def replace(path, expected, raw):
    safe_path(path)
    if path.read_bytes() != expected:
        raise ValueError(f'File changed: {path}')
    mode = stat.S_IMODE(path.stat().st_mode)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temporary.chmod(mode)
        safe_path(path)
        if path.read_bytes() != expected:
            raise ValueError(f'File changed: {path}')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def old_manifest(raw, root, expected_sha256):
    """Validate the fixed old schema/bindings, without consulting moved assets."""
    if not re.fullmatch('[0-9a-f]{64}', expected_sha256) or sha(raw) != expected_sha256:
        raise ValueError('Original asset manifest SHA256 differs')
    if len(raw) > assets.MAX_MANIFEST_BYTES:
        raise ValueError('Original manifest exceeds size limit')
    value = json.loads(raw)
    fields = {'schema_version', 'trees', 'files', 'links', 'file_count', 'size_bytes',
              'content_digest', 'ignored_names'}
    if (not isinstance(value, dict) or set(value) != fields or canonical(value) != raw
            or value['schema_version'] != assets.SCHEMA or value['links'] != []
            or value['ignored_names'] != ['__pycache__', '*.pyc']
            or not isinstance(value['files'], list) or not value['files']):
        raise ValueError('Original manifest is not the canonical unlinked asset schema')
    expected_trees = {key: dict(relative_path=relative, path=str(root / relative),
                               resolved_path=str(root / relative)) for key, relative in OLD_TREES.items()}
    if value['trees'] != expected_trees:
        raise ValueError('Original manifest is not the expected old layout')
    keys = []
    for row in value['files']:
        if not isinstance(row, dict) or set(row) != {'tree', 'relative_path', 'resolved_path', 'size_bytes', 'sha256'}:
            raise ValueError('Invalid original manifest file schema')
        tree, relative = row['tree'], row['relative_path']
        if (not isinstance(tree, str) or tree not in OLD_TREES or not isinstance(relative, str)
                or '\\' in relative or PurePosixPath(relative).is_absolute()
                or any(part in {'', '.', '..', '__pycache__'} or part.endswith('.pyc') for part in relative.split('/'))
                or row['resolved_path'] != str(root / OLD_TREES[tree] / relative)
                or type(row['size_bytes']) is not int or row['size_bytes'] < 0
                or not isinstance(row['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
            raise ValueError('Invalid original manifest file binding')
        keys.append((tree, relative))
    content = digest([{k: row[k] for k in ('tree', 'relative_path', 'size_bytes', 'sha256')} for row in value['files']])
    if (keys != sorted(set(keys)) or {k[0] for k in keys} != set(OLD_TREES)
            or type(value['file_count']) is not int or value['file_count'] != len(keys)
            or type(value['size_bytes']) is not int or value['size_bytes'] != sum(r['size_bytes'] for r in value['files'])
            or value['content_digest'] != content):
        raise ValueError('Original manifest totals/content digest differ')
    return value


def inspect(runtime_root, code_root, expected_sha256, expected_bindings=42, expected_recipes=43):
    root, code = Path(runtime_root).resolve(strict=True), Path(code_root).resolve(strict=True)
    manifest, gate_path = root / assets.MANIFEST, code / GATE
    safe_path(manifest)
    safe_path(gate_path)
    raw, gate_raw = manifest.read_bytes(), gate_path.read_bytes()
    previous = old_manifest(raw, root, expected_sha256)
    gate = json.loads(gate_raw)
    if gate.get('schema_version') != 'generation-capability-evidence.v1':
        raise ValueError('Unexpected capability evidence schema')
    recipes = {k: v for k, v in gate['recipes'].items()
               if k.startswith('robocasa.') and k.endswith('.mimicgen.v1')}
    if len(recipes) != expected_recipes or any(
            row.get('status') != 'pending_revalidation'
            or row.get('revalidation', {}).get('validation_performed') is not False
            or row['revalidation'].get('current_asset_manifest_sha256') != expected_sha256
            for row in recipes.values()):
        raise ValueError('Expected all affected recipes to remain pending with the old asset identity')
    candidates = list((code / 'config/generation').glob('robocasa-mimicgen*.json'))
    candidates += list((code / 'config/generation/robocasa-mimicgen-tasks').glob('*.json'))
    bindings = []
    for path in sorted(candidates):
        safe_path(path)
        data = path.read_bytes()
        value = json.loads(data)
        binding = value.get('runtime', value)
        matches = list(PATTERN.finditer(data))
        if 'assets_manifest_sha256' not in binding:
            if matches:
                raise ValueError(f'Unexpected nested manifest binding: {path}')
            continue
        if (binding['assets_manifest_sha256'] != expected_sha256 or len(matches) != 1
                or matches[0].group(2).decode() != expected_sha256):
            raise ValueError(f'Unexpected existing manifest binding: {path}')
        bindings.append({'path': str(path.relative_to(code)), 'before_sha256': sha(data),
                         'before_base64': base64.b64encode(data).decode()})
    if len(bindings) != expected_bindings:
        raise ValueError(f'Expected {expected_bindings} bindings, found {len(bindings)}')
    return dict(schema='mimicgen-asset-layout-migration.v1', migration_id=MIGRATION_ID,
                status='preview', runtime_root=str(root), code_root=str(code),
                original_manifest_sha256=expected_sha256, original_content_digest=previous['content_digest'],
                file_count=previous['file_count'], size_bytes=previous['size_bytes'],
                gate_sha256=sha(gate_raw), pending_recipe_ids=sorted(recipes),
                definition_bindings=len(bindings), bindings=bindings,
                native_generation_started=False, formal_revalidation_performed=False,
                gate_written=False), raw, gate_raw


def save(record, value):
    path = record / 'migration-result.json'
    raw = (json.dumps(value, indent=2, ensure_ascii=False) + '\n').encode()
    if path.exists():
        replace(path, path.read_bytes(), raw)
    else:
        write_new(path, raw)


def restore(record_dir):
    """Restore recorded bindings; preflight every live file before any write."""
    record = Path(os.path.abspath(record_dir))
    safe_path(record)
    value = json.loads((record / 'migration-result.json').read_bytes())
    if value.get('schema') != 'mimicgen-asset-layout-migration.v1':
        raise ValueError('Unexpected rollback record schema')
    root, code = Path(value['runtime_root']), Path(value['code_root'])
    manifest = root / assets.MANIFEST
    original = (record / 'assets-manifest.before.json').read_bytes()
    if sha(original) != value['original_manifest_sha256']:
        raise ValueError('Original manifest archive changed')
    safe_path(manifest)
    current = manifest.read_bytes() if manifest.exists() else None
    if current is not None and sha(current) not in {sha(original), value.get('new_manifest_sha256')}:
        raise ValueError('Live manifest changed; preserved for manual review')
    operations = []
    for binding in value['bindings']:
        relative = PurePosixPath(binding['path'])
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Unsafe definition path in rollback record')
        path = code / relative
        safe_path(path)
        before = base64.b64decode(binding['before_base64'], validate=True)
        if sha(before) != binding['before_sha256']:
            raise ValueError('Definition archive changed')
        now = path.read_bytes()
        if sha(now) not in {sha(before), binding.get('after_sha256')}:
            raise ValueError(f'Definition changed; preserved: {path}')
        operations.append((path, now, before))
    for path, now, before in reversed(operations):
        if now != before:
            replace(path, now, before)
    if current is None:
        write_new(manifest, original)
    elif current != original:
        replace(manifest, current, original)
    value['status'] = 'rolled_back_original_bindings'
    save(record, value)
    return value


def migrate(runtime_root, code_root, record_dir, expected_sha256, *, execute=False,
            expected_bindings=42, expected_recipes=43, workers=4):
    report, original, gate_raw = inspect(runtime_root, code_root, expected_sha256,
                                         expected_bindings, expected_recipes)
    root, code, record = (Path(report['runtime_root']), Path(report['code_root']),
                          Path(os.path.abspath(record_dir)))
    safe_path(record)
    record.relative_to(root / '.local-data')
    manifest, gate = root / assets.MANIFEST, code / GATE
    if record == manifest.parent or record in manifest.parents or manifest.parent in record.parents:
        raise ValueError('Record directory overlaps live asset manifest')
    if record.exists():
        raise FileExistsError(f'Use a new record directory: {record}')
    if not execute:
        return report
    record.mkdir(parents=True, exist_ok=False)
    write_new(record / 'assets-manifest.before.json', original)
    write_new(record / 'capability-gate.before.json', gate_raw)
    report['status'] = 'archived_before_prepare'
    save(record, report)
    try:
        safe_path(manifest)
        if manifest.read_bytes() != original or gate.read_bytes() != gate_raw:
            raise ValueError('Manifest or gate changed before preparation')
        manifest.unlink()
        summary = assets.prepare_manifest(root, workers=workers)
        new_raw = manifest.read_bytes()
        if sha(new_raw) != summary['manifest_sha256']:
            raise ValueError('Prepared manifest changed before ownership was recorded')
        report['new_manifest_sha256'] = sha(new_raw)
        report['new_manifest'] = summary
        write_new(record / 'assets-manifest.after.json', new_raw)
        save(record, report)
        payload = json.loads(new_raw)
        if (summary['content_digest'] != report['original_content_digest']
                or summary['file_count'] != report['file_count'] or summary['size_bytes'] != report['size_bytes']
                or payload['links'] or any(root not in Path(r['resolved_path']).parents for r in payload['files'])):
            raise ValueError('Relocated asset content or links changed')
        if gate.read_bytes() != gate_raw:
            raise ValueError('Capability gate changed during preparation')
        for binding in report['bindings']:
            before = base64.b64decode(binding['before_base64'])
            after = PATTERN.sub(lambda m: m.group(1) + report['new_manifest_sha256'].encode() + m.group(3), before)
            binding['after_sha256'] = sha(after)
        report['status'] = 'prepared_before_rebinding'
        save(record, report)
        for binding in report['bindings']:
            before = base64.b64decode(binding['before_base64'])
            after = PATTERN.sub(lambda m: m.group(1) + report['new_manifest_sha256'].encode() + m.group(3), before)
            replace(code / binding['path'], before, after)
        if gate.read_bytes() != gate_raw or manifest.read_bytes() != new_raw:
            raise ValueError('Manifest or gate changed during rebinding')
        report['status'] = 'completed_pending_revalidation'
        save(record, report)
    except BaseException as exc:
        report['error'] = str(exc)
        save(record, report)
        try:
            restored = restore(record)
            report['status'] = restored['status']
        except (ValueError, OSError) as recovery_error:
            report['status'] = 'failed_requires_review'
            report['restoration_error'] = str(recovery_error)
        save(record, report)
        raise
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-root', type=Path)
    parser.add_argument('--code-root', type=Path, default=ROOT)
    parser.add_argument('--record-dir', type=Path, required=True)
    parser.add_argument('--expected-sha256')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--restore', action='store_true')
    args = parser.parse_args()
    if args.restore:
        if args.execute:
            parser.error('--restore and --execute are mutually exclusive')
        result = restore(args.record_dir)
    else:
        if args.runtime_root is None or args.expected_sha256 is None:
            parser.error('--runtime-root and --expected-sha256 are required')
        result = migrate(args.runtime_root, args.code_root, args.record_dir, args.expected_sha256,
                         execute=args.execute, workers=args.workers)
    print(json.dumps({k: v for k, v in result.items() if k != 'bindings'}, indent=2))


if __name__ == '__main__':
    main()
