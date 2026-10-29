#!/usr/bin/env python3
"""Serial, bounded capture acceptance campaign; no physical-device claims.

Run a 2-episode diagnostic before an independent formal batch (default 10 episodes).
Explicit 20-episode batches remain supported. This validator
never writes capability gates and never retries or hides a rejected episode.
Create STOP in the batch directory to stop after the current candidate closes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import signal
import subprocess
import sys
import time
import numpy as np

from local_platform.generation.capture_admission import get_catalog as capture_catalog
from local_platform.generation.catalog import get_catalog
from local_platform.generation.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation.acceptance import (MIN_FORMAL_EPISODES,
    admission_evidence_fields, validation_scope)
from audit_native_capture import audit
from audit_portable_capture import audit_candidate
from validate_data_capture import PORTABLE_RECIPE_IDS


ROOT = Path(__file__).resolve().parents[2]
TASKS = ('PushCube-v1', 'PickCube-v1', 'stack_blocks_two', 'portable_panda_push_cube_v1')


def generation_catalog_for_task(task):
    return get_catalog({}, recipe_ids=PORTABLE_RECIPE_IDS) if task == 'portable_panda_push_cube_v1' else get_catalog({})


def policy_identity():
    files = {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
            for name in ('validate_capture_batch.py', 'validate_native_capture.py',
                         'validate_data_capture.py', 'audit_native_capture.py', 'audit_portable_capture.py')}
    files['acceptance.py'] = hashlib.sha256((ROOT / 'local_platform/generation/acceptance.py').read_bytes()).hexdigest()
    files['capture_admission.py'] = hashlib.sha256((ROOT / 'local_platform/generation/capture_admission.py').read_bytes()).hexdigest()
    return files


def verified_result(report, recipe, data_dir):
    if (report.get('passed') is not True or report.get('accepted_episodes') != 1
            or report.get('identity_sha256') != recipe['identity_sha256']
            or report.get('capture_code_sha256') != recipe['execution']['code_sha256']
            or report.get('hardware_validated') != []):
        raise ValueError('Candidate failed or its frozen identity differs')
    directory = data_dir / 'datasets' / report['dataset_id']
    if directory.parent != data_dir / 'datasets' or not directory.is_dir():
        raise ValueError('Invalid published capture dataset path')
    manifest = read_manifest(directory)
    if manifest.get('accepted_episodes') != 1 or manifest.get('native_success_verified') is not True:
        raise ValueError('Capture publication is incomplete')
    metadata, arrays = next(iter_episodes(directory))
    if (metadata['provenance']['seed'] if 'seed' in metadata['provenance'] else metadata['provenance']['scene']['seed']) != report['seed']:
        raise ValueError('Published seed differs from the requested new scene')
    if recipe['capture_backend'] == 'portable':
        # Protocol v1 has its own independent direct-MuJoCo audit. Do not
        # infer same-frame correctness from the native-v2 benchmark schema.
        result = audit_candidate(data_dir.parent / (data_dir.name + '.json'), directory,
                                 expected_seed=report['seed'], expected_renderer='nvidia')
    else:
        result = audit(directory)
    initial = {name: np.round(value[0], 6).tolist() for name, value in arrays.items()
               if name in {'state__object_pose_world_wxyz', 'state__goal_pose_world_wxyz', 'state__cube_position_m'}}
    if not initial:
        raise ValueError('No measured initial object placement for scene diversity audit')
    result['initial_object_state_sha256'] = hashlib.sha256(json.dumps(initial, sort_keys=True).encode()).hexdigest()
    return directory, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--task', choices=TASKS, required=True)
    parser.add_argument('--count', type=int, choices=(2, 10, 20), default=MIN_FORMAL_EPISODES,
                        help='Formal target defaults to 10; use 2 for a diagnostic batch')
    parser.add_argument('--seed-start', type=int, required=True)
    parser.add_argument('--max-wall-seconds', type=int, default=2400)
    parser.add_argument('--max-bytes', type=int, default=2 * 1024**3)
    args = parser.parse_args()
    if args.directory.exists() or not 0 <= args.seed_start <= 2**31 - args.count:
        raise ValueError('Use a fresh batch directory and valid distinct seeds')
    if not 630 <= args.max_wall_seconds <= 7200 or not 128 * 1024**2 <= args.max_bytes <= 8 * 1024**3:
        raise ValueError('Batch budget exceeds supported limits')
    args.directory.mkdir(parents=True)
    recipe = next(r for r in capture_catalog(generation_catalog_for_task(args.task))['items'] if r['task_id'] == args.task)
    report = {'schema_version': 'native-capture-batch.v1', 'status': 'running', 'passed': False,
              'hardware_validated': [], 'recipe_id': recipe['id'], 'identity_sha256': recipe['identity_sha256'],
              'capture_code_sha256': recipe['execution']['code_sha256'], 'policy_files': policy_identity(),
              'target_episodes': args.count, 'seeds': list(range(args.seed_start, args.seed_start + args.count)),
              'max_wall_seconds': args.max_wall_seconds, 'max_bytes': args.max_bytes,
              'candidates': [], 'accepted_episodes': 0,
              'validation_scope': validation_scope(args.count)}
    started = time.monotonic()
    path = args.directory / 'report.json'
    child = None
    try:
        if not recipe['dependencies_available']:
            raise ValueError(recipe['reason'])
        atomic_json(path, report)
        families, placements = set(), set()
        for seed in report['seeds']:
            if (args.directory / 'STOP').exists():
                report['status'] = 'stopped_at_candidate_boundary'
                break
            # A session has a 600-second budget; do not start unless its entire
            # budget plus bounded shutdown fits within the remaining batch time.
            if time.monotonic() - started + 630 > args.max_wall_seconds:
                report['status'] = 'wall_budget_before_next_candidate'
                break
            if sum(p.stat().st_size for p in args.directory.rglob('*') if p.is_file()) + 128 * 1024**2 > args.max_bytes:
                report['status'] = 'byte_budget_before_next_candidate'
                break
            if policy_identity() != report['policy_files']:
                raise ValueError('Validation policy changed during the batch')
            data = args.directory / f'seed-{seed}'
            candidate_report = args.directory / f'seed-{seed}.json'
            script = 'validate_data_capture.py' if recipe['capture_backend'] == 'portable' else 'validate_native_capture.py'
            command = [sys.executable, str(ROOT / 'scripts/validation' / script),
                       '--data-dir', str(data), '--report', str(candidate_report), '--seed', str(seed)]
            if recipe['capture_backend'] != 'portable':
                command += ['--task', args.task, '--mode', 'complete']
            with (args.directory / f'seed-{seed}.log').open('w') as stream:
                child = subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
                child.wait(timeout=630)
            value = json.loads(candidate_report.read_text()) if candidate_report.exists() else {'passed': False, 'error': 'Missing candidate report'}
            if value.get('seed') != seed:
                raise ValueError('Candidate report seed differs from its frozen batch request')
            entry = {'seed': seed, 'returncode': child.returncode, 'report_path': str(candidate_report),
                     'passed': value.get('passed', False)}
            report['candidates'].append(entry)
            if child.returncode != 0:
                raise ValueError('Candidate rejected; retained original report: ' + str(candidate_report))
            directory, checked = verified_result(value, recipe, data)
            family = checked['episodes'][0]['source_family_id']
            if family in families:
                raise ValueError('Distinct scenes reused a source family')
            if checked['initial_object_state_sha256'] in placements:
                raise ValueError('Distinct seeds repeated the measured initial object placement')
            families.add(family)
            placements.add(checked['initial_object_state_sha256'])
            audit_path = args.directory / f'seed-{seed}-audit.json'
            atomic_json(audit_path, checked)
            entry.update(dataset_path=str(directory), audit_path=str(audit_path),
                         dataset_sha256=checked['dataset_sha256'], episodes=checked['episodes'],
                         initial_object_state_sha256=checked['initial_object_state_sha256'])
            report['accepted_episodes'] += 1
            report['elapsed_seconds'] = round(time.monotonic() - started, 2)
            atomic_json(path, report)
            print(json.dumps({'seed': seed, 'accepted': report['accepted_episodes'], 'target': args.count}), flush=True)
        if report['accepted_episodes'] == args.count:
            report.update(status='passed', passed=True)
    except BaseException as exc:
        report.update(status='failed', error_type=type(exc).__name__, error=str(exc)[:2000])
        raise
    finally:
        if child is not None and child.poll() is None:
            # The child catches KeyboardInterrupt in finally and closes its
            # CaptureService, which terminates the native worker it owns.
            child.send_signal(signal.SIGINT)
            try:
                child.wait(timeout=30)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=10)
        report['elapsed_seconds'] = round(time.monotonic() - started, 2)
        if args.count >= MIN_FORMAL_EPISODES and report['accepted_episodes'] > 0:
            admission = admission_evidence_fields(report['accepted_episodes'], args.count,
                shortfall_reason=report.get('error') or report['status'])
            report.update({key:value for key,value in admission.items() if key != 'status'})
            report['admission_status'] = admission['status']
        atomic_json(path, report)
    print(str(path), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
