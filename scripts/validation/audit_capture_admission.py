#!/usr/bin/env python3
"""Independently audit retained capture successes; never rewrite the batch or gate."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from local_platform.generation.acceptance import admission_evidence_fields
from local_platform.generation.capture_admission import selected_catalog
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import file_digest
from audit_portable_capture import validate_batch_shape
from validate_capture_batch import verified_result


def audit_admission(directory):
    directory = Path(directory)
    path = directory/'report.json'
    batch = read_json(path)
    candidates = validate_batch_shape(batch, batch.get('target_episodes'), allow_partial=True)
    recipe = next(iter(selected_catalog(batch['recipe_id'], {})['items']), None)
    if (recipe is None or not recipe['dependencies_available']
            or recipe['identity_sha256'] != batch['identity_sha256']
            or recipe['execution']['code_sha256'] != batch['capture_code_sha256']
            or batch.get('hardware_validated') != []):
        raise ValueError('Current capture identity or dependencies differ from the batch')
    rows, families, placements = [], set(), set()
    for candidate in candidates:
        report_path = directory/f"seed-{candidate['seed']}.json"
        if Path(candidate['report_path']).resolve() != report_path.resolve():
            raise ValueError('Candidate report path differs')
        child = read_json(report_path)
        if recipe['capture_backend'] == 'portable':
            policies = child['policy_files']
        else:
            policies = {'validate_native_capture.py': child['validation_policy_sha256']}
        if not policies or not all(batch['policy_files'][k] == v for k, v in policies.items()):
            raise ValueError('Child validation policy differs from its batch')
        dataset, checked = verified_result(child, recipe, directory/f"seed-{candidate['seed']}")
        if dataset.resolve() != Path(candidate['dataset_path']).resolve() or checked['dataset_sha256'] != candidate['dataset_sha256']:
            raise ValueError('Candidate dataset identity differs')
        family, placement = checked['episodes'][0]['source_family_id'], checked['initial_object_state_sha256']
        if family in families or placement in placements:
            raise ValueError('Capture candidates repeat a source family or initial placement')
        families.add(family); placements.add(placement)
        rows.append(dict(seed=candidate['seed'], report_sha256=file_digest(report_path), audit=checked))
    return dict(schema_version='capture-positive-success-audit.v1',
        **admission_evidence_fields(len(rows), batch['target_episodes'], shortfall_reason=batch.get('error') or batch['status']),
        recipe_id=batch['recipe_id'], identity_sha256=batch['identity_sha256'], capture_code_sha256=batch['capture_code_sha256'],
        accepted_episodes=len(rows), hardware_validated=[], original_batch_status=batch['status'],
        batch_report=str(path.resolve()), batch_sha256=file_digest(path), episodes=rows,
        scope='Same independent per-candidate protocol/native/array audits; original reports and manifests remain unchanged.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', required=True, type=Path)
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args(argv)
    if args.report.exists():
        parser.error('Use a new output; historical evidence is immutable')
    atomic_json(args.report, audit_admission(args.batch))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
