"""Inventory retention units without deleting or rewriting historical evidence.

Current gate/database references protect a complete batch. Lack of a reference
never proves deletion is safe; unmatched batches remain pending review.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


VALIDATION_ROOTS = ('validation', 'benchmark-validation', 'benchmark-ui-validation',
                    'media-validation', 'training-validation', 'vla-validation',
                    'external-model-validations', 'model-integration-acceptance', 'qa')


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from strings(child)


def measure(root):
    counts = collections.Counter()
    seen = set()
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(base) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                counts['symlinks'] += 1
            elif stat.S_ISDIR(info.st_mode):
                counts['directories'] += 1
            elif stat.S_ISREG(info.st_mode):
                counts['files'] += 1
            else:
                counts['special'] += 1
            key = (info.st_dev, info.st_ino)
            if key not in seen:
                counts['allocated_bytes'] += info.st_blocks * 512
                seen.add(key)
    return dict(counts)


def audit(project, platform, *, previous_project=None):
    project, platform = Path(project).resolve(), Path(platform).resolve()
    local = project / '.local-data'
    units = {}
    for name in (*VALIDATION_ROOTS, 'maintenance'):
        for path in sorted((local / name).glob('*')):
            if path.is_dir() and not path.is_symlink():
                units[path] = 'maintenance' if name == 'maintenance' else 'validation'
    for path in sorted((local / 'retired-worktree-assets').glob('*/*')):
        if path.is_dir() and not path.is_symlink():
            units[path] = 'retired_archive'
    references = collections.defaultdict(list)
    roots = [project]
    if previous_project is not None:
        previous_project = Path(previous_project)
        if not previous_project.is_absolute() or '..' in previous_project.parts:
            raise ValueError('Previous project must be an explicit absolute path')
        roots.append(previous_project)
    prefixes = '|'.join(re.escape(str(root)) for root in roots)
    path_pattern = re.compile(r'(?<![\w/.-])(?:(?:' + prefixes
                              + r')/)?\.local-data/[^\s"\'<>;,}\]]+')

    def local_path(path):
        if previous_project is not None and path.is_relative_to(previous_project / '.local-data'):
            path = path.relative_to(previous_project)
        return project / path

    def reference(value, kind, origin):
        for text in strings(value):
            for match in path_pattern.finditer(text):
                path = local_path(Path(match.group(0).rstrip(').')))
                for unit in units:
                    if path == unit or path.is_relative_to(unit):
                        references[unit].append({'kind': kind, 'origin': origin, 'path': str(path.relative_to(project))})

    gate_path = project / 'config/generation/capability-gate.json'
    gate = json.loads(gate_path.read_text())
    report_checks = []
    for recipe, entry in gate['recipes'].items():
        kind = 'current_gate_passed' if entry.get('status') == 'passed' else 'current_gate_pending_or_failed'
        reference(entry, kind, recipe)
        report, expected = entry.get('report'), entry.get('report_sha256')
        if report and expected:
            path = local_path(Path(report))
            actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            report_checks.append({'recipe': recipe, 'path': report, 'expected_sha256': expected,
                                  'status': 'matched' if actual == expected else 'missing' if actual is None else 'changed'})
    for path in sorted(platform.rglob('*.sqlite3')):
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        try:
            for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                identifier = '"' + table.replace('"', '""') + '"'
                for row in db.execute('SELECT * FROM ' + identifier):
                    reference(row, 'current_database_reference', f'{path.relative_to(platform)}:{table}')
        finally:
            db.close()
    settings = platform / 'settings.json'
    if settings.exists():
        reference(json.loads(settings.read_text()), 'current_settings_reference', 'platform/settings.json')
    # Historical reports document retention reasons but do not confer validity.
    for path in sorted((project / 'docs/validation').glob('*.json')):
        reference(path.read_text(), 'historical_report_reference', str(path.relative_to(project)))

    rows = []
    for path, category in units.items():
        refs = sorted({json.dumps(x, sort_keys=True) for x in references[path]})
        refs = [json.loads(x) for x in refs]
        kinds = {x['kind'] for x in refs}
        if any(x.startswith('current_') for x in kinds):
            status = 'protected_current_reference'
            reason = 'Referenced by current gate, business records or settings; protect the complete batch and dependencies.'
        elif category == 'retired_archive':
            status = 'retained_archive_unique_or_recovery'
            reason = 'Retired snapshot with unique payloads or recovery mappings; not a complete executable environment or independent backup.'
        elif refs:
            status = 'retained_historical_evidence'
            reason = 'Historical report references remain; no deletion eligibility inferred from age or absence in the current gate.'
        else:
            status = 'retained_pending_dependency_review'
            reason = 'No recognized current/historical reference found; uniqueness and future dependencies are unresolved, so preserve all contents.'
        rows.append({'path': str(path.relative_to(project)), 'category': category, 'status': status,
                     'delete_authorized': False, 'reason': reason, 'inventory': measure(path), 'references': refs})
    return {'schema_version': 'data-retention-catalog.v1', 'canonical_platform': str(platform.relative_to(project)),
            'gate_sha256': hashlib.sha256(gate_path.read_bytes()).hexdigest(),
            'read_only': True, 'rule': 'Reference-based protection is conservative; retention status is not a new qualification or deletion plan.',
            'units': rows, 'status_counts': dict(collections.Counter(x['status'] for x in rows)),
            'gate_report_checks': report_checks,
            'gate_report_check_counts': dict(collections.Counter(x['status'] for x in report_checks))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--previous-project', type=Path, help='Original project root of retained evidence after a move')
    parser.add_argument('--platform', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.project, args.platform, previous_project=args.previous_project)
    with args.output.open('x') as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    print(json.dumps({'units': len(result['units']), 'status_counts': result['status_counts'],
                      'gate_report_checks': result['gate_report_check_counts']}))


if __name__ == '__main__':
    main()
