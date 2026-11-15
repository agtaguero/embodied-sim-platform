#!/usr/bin/env python3
"""Run pinned native tasks in isolated processes; never infer policy scores."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / ".sim-platform-root").is_file()
    or ((parent / "local_platform").is_dir() and (parent / "scripts").is_dir())
)
sys.path.insert(0, str(ROOT))
from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, manifest, manifest_digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--benchmark', required=True, choices=ACTIVE_BENCHMARKS)
    parser.add_argument('--python', type=Path, help='Explicit isolated interpreter; defaults to registered project runtime')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--suite')
    parser.add_argument('--task', action='append')
    parser.add_argument('--robotwin-task-config', choices=('clean', 'randomized'))
    parser.add_argument('--steps', type=int, default=2)
    parser.add_argument('--workers', type=int, choices=(1, 2), default=1)
    parser.add_argument('--timeout', type=int, default=90)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.robotwin_task_config and args.benchmark != 'robotwin':
        parser.error('--robotwin-task-config only applies to RoboTwin')
    if not 1 <= args.steps <= 20000 or not 10 <= args.timeout <= 7200:
        parser.error('Invalid step or process time budget')
    interpreter = args.python or ROOT / '.runtimes/envs' / args.benchmark / 'bin/python'
    if not interpreter.is_file():
        parser.error(f'Interpreter missing: {interpreter}')
    # Do not resolve the interpreter symlink: the venv path defines dependencies.
    interpreter = interpreter.absolute()
    data = manifest(args.benchmark)
    tasks = [task for task in data['tasks'] if not args.suite or task['suite'] == args.suite]
    if args.task:
        if set(args.task) - {task['id'] for task in tasks}:
            parser.error('Task is absent from the requested pinned suite')
        tasks = [task for task in tasks if task['id'] in args.task]
    if not tasks:
        parser.error('Selection is empty')
    output = args.output.absolute()
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = {'benchmark_id': args.benchmark, 'started_at': datetime.now(timezone.utc).isoformat(),
              'source': data['source'], 'manifest_sha256': manifest_digest(args.benchmark),
              'python': str(interpreter), 'scope': 'Native reset and short zero-action transitions; not model evaluation',
              'eligible_for_comparison': False, 'planned_tasks': len(tasks), 'completed': False, 'tasks': []}
    if args.benchmark == 'robotwin':
        report['task_config'] = args.robotwin_task_config or 'clean'

    def validate(index, task):
        directory = output / f'{index:04d}'
        directory.mkdir()
        spec = {'benchmark_id': args.benchmark, 'task_id': task['id'],
                'backend_id': 'mujoco' if args.benchmark in {'robocasa', 'libero'} else 'sapien',
                'policy_id': 'zero', 'episodes': 1, 'max_steps': min(args.steps, task.get('max_episode_steps') or args.steps),
                'seed': 0, 'capture_mode': 'none', 'task_manifest_sha256': report['manifest_sha256']}
        if args.source:
            spec['source_path'] = str(args.source.absolute())
        if args.benchmark == 'robotwin':
            spec['robotwin_task_config'] = report['task_config']
        if args.benchmark == 'robocasa':
            splits = task.get('dataset_splits') or ['target']
            spec['dataset_split'] = 'target' if 'target' in splits else splits[0]
        (directory / 'spec.json').write_text(json.dumps(spec))
        env = dict(os.environ, PYTHONPATH=str(ROOT), OMP_NUM_THREADS='1', MKL_NUM_THREADS='1',
                   MUJOCO_GL='egl', MPLCONFIGDIR=str(ROOT / '.cache/matplotlib'),
                   MS_ASSET_DIR=str(ROOT / '.runtimes/assets/maniskill'),
                   TORCH_EXTENSIONS_DIR=str(ROOT / '.cache/robotwin/torch-extensions'))
        tick = time.monotonic()
        error = None
        with (directory / 'worker.log').open('w') as log:
            process = subprocess.Popen([str(interpreter), '-u', str(ROOT / 'local_platform/worker.py'),
                                        '--spec', str(directory / 'spec.json'), '--output-dir', str(directory)],
                                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = process.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
                code, error = process.returncode, 'native process timeout'
        result = None
        try:
            result = json.loads((directory / 'result.json').read_text())
            if code != 0 or result['provenance']['task'] != task['id'] or result['provenance']['is_mock'] is not False:
                raise ValueError('Native exit or provenance mismatch')
            if result['provenance'].get('task_manifest_sha256') != report['manifest_sha256']:
                raise ValueError('Native task manifest differs from the planned catalog')
            if len(result['episodes']) != 1 or not 0 < result['episodes'][0]['steps'] <= spec['max_steps']:
                raise ValueError('Native execution did not produce the planned transitions')
            if args.benchmark == 'robotwin' and result['episodes'][0].get('physics_steps', 0) <= 0:
                raise ValueError('Native RoboTwin execution did not advance physics')
        except (OSError, ValueError, KeyError) as exc:
            error = error or f'{exc}: ' + (directory / 'worker.log').read_text(errors='replace')[-2000:]
        return {'task_id': task['id'], 'suite': task['suite'], 'status': 'passed' if not error else 'failed',
                'duration_seconds': round(time.monotonic() - tick, 3), 'exit_code': code,
                'episodes': result.get('episodes') if result else None, 'error': error,
                'evidence_directory': str(directory)}

    def save():
        report['passed'] = sum(task['status'] == 'passed' for task in report['tasks'])
        report['failed'] = sum(task['status'] == 'failed' for task in report['tasks'])
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        temporary = output / 'report.json.tmp'
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(output / 'report.json')
    save()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(validate, index, task) for index, task in enumerate(tasks)]
        for future in as_completed(futures):
            result = future.result()
            report['tasks'].append(result)
            save()
            print(f"{len(report['tasks'])}/{len(tasks)} {result['task_id']}: {result['status']}", flush=True)
    report['completed'] = True
    save()
    return int(report['failed'] != 0)


if __name__ == '__main__':
    raise SystemExit(main())
