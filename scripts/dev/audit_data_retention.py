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


def _report_status(project, path, expected, digests):
    """An accessible source copy cannot establish that the report moved with the project."""
    if not path.is_relative_to(project) or '..' in path.parts:
        return 'unmapped'
    try:
        target = path.resolve()
    except RuntimeError:  # Symlink loop
        return 'unmapped'
    if not target.is_relative_to(project):
        return 'unmapped'
    try:
        info = target.stat()
    except (FileNotFoundError, NotADirectoryError):
        return 'missing'
    if not stat.S_ISREG(info.st_mode):
        return 'missing'
    # A batch can share a report. Reuse its bytes' digest, never another recipe's verdict.
    key = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    if key not in digests:
        digest = hashlib.sha256()
        with target.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
        digests[key] = digest.hexdigest()
    return 'matched' if digests[key] == expected else 'changed'


def _paths(project, previous):
    project = Path(project).resolve()
    if previous is not None:
        previous = Path(previous)
        if not previous.is_absolute() or '..' in previous.parts:
            raise ValueError('Previous project must be an explicit absolute path')

    def local_path(path):
        if previous is not None and path.is_relative_to(previous / '.local-data'):
            path = path.relative_to(previous)
        return project / path

    return project, previous, local_path


def _gate(project, local_path):
    gate = (project / 'config/generation/capability-gate.json').read_bytes()
    recipes = json.loads(gate)['recipes']
    summary = {'gate_sha256': hashlib.sha256(gate).hexdigest()}
    digests = {}
    for field in ('report', 'raw_report'):
        checks = []
        for recipe, entry in recipes.items():
            report, expected = entry.get(field), entry.get(field + '_sha256')
            if report and expected:
                path = local_path(Path(report))
                checks.append({'recipe': recipe, 'path': report, 'expected_sha256': expected,
                               'status': _report_status(project, path, expected, digests)})
        summary[f'gate_{field}_checks'] = checks
        summary[f'gate_{field}_check_counts'] = dict(collections.Counter(row['status'] for row in checks))
    return recipes, summary


def audit_reports(project, *, previous_project=None):
    """Recheck only directly pinned reports, without a platform database or a data inventory."""
    project, _, local_path = _paths(project, previous_project)
    recipes, summary = _gate(project, local_path)
    pinned = {row['recipe'] for key in ('gate_report_checks', 'gate_raw_report_checks') for row in summary[key]}
    return {'schema_version': 'data-retention-gate.v1', 'read_only': True,
            'recipes_without_pinned_report': len(recipes) - len(summary['gate_report_checks']),
            'recipes_without_any_pinned_report': len(recipes) - len(pinned), **summary}


def audit(project, platform, *, previous_project=None):
    project, previous_project, local_path = _paths(project, previous_project)
    platform = Path(platform).resolve()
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
    roots = [project] if previous_project is None else [project, previous_project]
    prefixes = '|'.join(re.escape(str(root)) for root in roots)
    path_pattern = re.compile(r'(?<![\w/.-])(?:(?:' + prefixes
                              + r')/)?\.local-data/[^\s"\'<>;,}\]]+')

    def reference(value, kind, origin):
        for text in strings(value):
            for match in path_pattern.finditer(text):
                path = local_path(Path(match.group(0).rstrip(').')))
                for unit in units:
                    if path == unit or path.is_relative_to(unit):
                        references[unit].append({'kind': kind, 'origin': origin, 'path': str(path.relative_to(project))})

    recipes, summary = _gate(project, local_path)
    for recipe, entry in recipes.items():
        kind = 'current_gate_passed' if entry.get('status') == 'passed' else 'current_gate_pending_or_failed'
        reference(entry, kind, recipe)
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
            'read_only': True, 'rule': 'Reference-based protection is conservative; retention status is not a new qualification or deletion plan.',
            'units': rows, 'status_counts': dict(collections.Counter(x['status'] for x in rows)),
            **summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--previous-project', type=Path,
                        help='Map original .local-data report paths into this project. External paths stay unmapped.')
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument('--platform', type=Path)
    scope.add_argument('--gate-only', action='store_true',
                       help='Check pinned primary and raw reports separately, skipping databases and unit scans.')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.gate_only:
        result = audit_reports(args.project, previous_project=args.previous_project)
    else:
        result = audit(args.project, args.platform, previous_project=args.previous_project)
    with args.output.open('x') as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    summary = {'gate_report_checks': result['gate_report_check_counts'],
               'gate_raw_report_checks': result['gate_raw_report_check_counts']}
    if args.gate_only:
        summary['recipes_without_pinned_report'] = result['recipes_without_pinned_report']
        summary['recipes_without_any_pinned_report'] = result['recipes_without_any_pinned_report']
    else:
        summary.update(units=len(result['units']), status_counts=result['status_counts'])
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
