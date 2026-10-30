#!/usr/bin/env python3
"""Verify retained RoboTwin bytes once and fill declared dense-padding gaps.

This offline tool never imports a simulator, creates a generation job, updates a
capability gate, or substitutes stored geometry for the official success check.
Historical audit applicability must be reviewed separately and hash-bound by the
coverage document. It is intentionally not a standalone admission decision.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import time

import numpy as np


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def check_dense_padding(metadata, arrays):
    t = metadata['T']
    width = len(metadata['profile']['joint_order'])
    mask = arrays['command__valid_substeps']
    if mask.dtype != np.bool_ or mask.shape != (t, 15):
        raise ValueError('Invalid dense mask schema')
    counts = mask.sum(axis=1)
    if not (np.all((counts >= 1) & (counts <= 15))
            and np.array_equal(mask, np.arange(15)[None, :] < counts[:, None])
            and np.all(counts[:-1] == 15)):
        raise ValueError('Invalid dense valid-prefix mask')
    if int(counts.sum()) != metadata['quality']['physics_steps']:
        raise ValueError('Valid substep count differs from recorded physics steps')
    padding = 0
    for name in ('joint_drive_position', 'joint_drive_velocity', 'feedforward_force'):
        key = 'command__' + name
        a = arrays[key]
        if a.shape != (t, 15, width) or a.dtype != np.float32 or not np.isfinite(a).all():
            raise ValueError('Invalid dense command: ' + key)
        if np.any(a[~mask] != 0):
            raise ValueError('Nonzero command outside the valid mask: ' + key)
        if metadata['arrays'][key] != {'shape': list(a.shape), 'dtype': str(a.dtype)}:
            raise ValueError('Dense descriptor mismatch')
        padding += int(a[~mask].size)
    return {'status': 'passed', 'valid_prefix_mask': True, 'zero_padding_values': padding,
            'physics_steps': int(counts.sum()), 'array_fields_read': 4}


def check_completion_flags(metadata, arrays):
    t = metadata['T']
    terminated, truncated = arrays['terminated'], arrays['truncated']
    if (terminated.shape != (t,) or truncated.shape != (t,)
            or terminated.dtype != np.bool_ or truncated.dtype != np.bool_
            or not terminated[-1] or terminated[:-1].any() or truncated.any()):
        raise ValueError('Expert completion must terminate exactly on the final transition')
    return {'status': 'passed', 'array_fields_read': 2}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--coverage', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise ValueError('Output already exists; reuse verified result, do not repeat payload reads')
    start = time.monotonic()
    plan = json.loads(args.plan.read_text())
    coverage = json.loads(args.coverage.read_text())
    inventory_ref = plan['source_inventory']
    if sha(inventory_ref['path']) != inventory_ref['sha256']:
        raise ValueError('Inventory changed')
    inventory = json.loads(Path(inventory_ref['path']).read_text())
    requested = plan['scope']['recipe_ids']
    rows = {r['recipe_id']: r for r in inventory['recipes']}
    if set(coverage['recipes']) != set(requested) or len(requested) != len(set(requested)):
        raise ValueError('Coverage must bind exactly the requested recipes')
    limits = plan['limits']
    checked_paths = set()
    result = {'schema_version': 'robotwin-retained-byte-check.v1', 'status': 'running',
              'plan_sha256': sha(args.plan), 'coverage_sha256': sha(args.coverage),
              'native_executions': 0, 'hash_reads_per_payload': 1, 'episodes': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    journal = args.output.with_suffix('.jsonl')
    with journal.open('x') as log:
        for rid in requested:
            row = rows[rid]
            checks = coverage['recipes'][rid]['missing_checks']
            if set(checks) - {'dense_padding', 'completion_flags'}:
                raise ValueError('Unsupported missing check; requires separate review')
            for ref in [row['selected_report'], row['canonical']['manifest'], *coverage['recipes'][rid]['history']]:
                if sha(ref['path']) != ref['sha256']:
                    raise ValueError('Historical evidence changed: ' + ref['path'])
            for ep in row['canonical']['episodes']:
                if time.monotonic() - start > limits['max_wall_seconds_per_batch']:
                    raise TimeoutError('Offline processing budget reached')
                if shutil.disk_usage(args.output.parent).free < limits['minimum_free_bytes']:
                    raise OSError('Free-space boundary reached')
                if sha(ep['metadata']['path']) != ep['metadata']['sha256']:
                    raise ValueError('Episode metadata changed')
                metadata = json.loads(Path(ep['metadata']['path']).read_text())
                path = Path(ep['array']['path'])
                if path in checked_paths or path.is_symlink():
                    raise ValueError('Duplicate or symlink payload')
                checked_paths.add(path)
                before = path.stat()
                actual = sha(path)
                if actual != metadata['array_sha256'] or before.st_size != metadata['size_bytes']:
                    raise ValueError('Payload hash/size mismatch: ' + str(path))
                entry = {'recipe_id': rid, 'candidate_id': metadata['candidate_id'],
                         'path': str(path), 'sha256': actual, 'size_bytes': before.st_size,
                         'metadata_sha256': ep['metadata']['sha256'], 'missing_checks_filled': {}}
                if checks:
                    with np.load(path, allow_pickle=False) as archive:
                        if 'dense_padding' in checks:
                            keys = ['command__valid_substeps', 'command__joint_drive_position',
                                    'command__joint_drive_velocity', 'command__feedforward_force']
                            entry['missing_checks_filled']['dense_padding'] = check_dense_padding(
                                metadata, {k: archive[k] for k in keys})
                        if 'completion_flags' in checks:
                            entry['missing_checks_filled']['completion_flags'] = check_completion_flags(
                                metadata, {k: archive[k] for k in ('terminated', 'truncated')})
                after = path.stat()
                fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
                if any(getattr(before, f) != getattr(after, f) for f in fields):
                    raise ValueError('Payload changed during verification')
                entry['stat_after'] = {f: getattr(after, f) for f in fields}
                result['episodes'].append(entry)
                log.write(json.dumps(entry, ensure_ascii=False) + '\n'); log.flush()
    result.update(status='passed', elapsed_seconds=time.monotonic()-start,
                  payload_count=len(result['episodes']),
                  payload_bytes=sum(e['size_bytes'] for e in result['episodes']))
    payload = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if len(payload.encode()) + journal.stat().st_size > limits['max_new_output_bytes']:
        raise ValueError('Output budget reached')
    with args.output.open('x') as f:
        f.write(payload)
    print(json.dumps({k: v for k, v in result.items() if k != 'episodes'}))


if __name__ == '__main__':
    main()
