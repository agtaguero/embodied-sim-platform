"""Bind native task/lane outcomes and optional recordings to their invocation."""
import json
from pathlib import Path
import re

from local_platform.native.input_identity import file_identity
from ..runners.libero import resolve_task


def artifact(path, root):
    if path.resolve(strict=True) != path or not path.is_relative_to(root):
        raise ValueError('Native LIBERO evidence must stay in its invocation directory')
    return {'path': str(path), **file_identity(path)}


def _video(media, directory, output, run_id):
    if not media or 'manifest' not in media:
        if media and media.get('status') != 'error':
            raise ValueError('LIBERO recording claims evidence without a manifest')
        return None
    path = directory / 'media.json'
    if artifact(path, output) != media['manifest'] or path.stat().st_size > 64 * 1024:
        raise ValueError('LIBERO media manifest differs from its case evidence')
    value = json.loads(path.read_text())
    if (value.get('schema') != 'native-evaluation-media.v1' or value.get('outer_run_id') != run_id
            or value.get('camera') != 'agentview' or value.get('status') != media['status']
            or value.get('partial') != media['partial']):
        raise ValueError('LIBERO media identity differs from its native case')
    clips = value['clips']
    if not clips:
        if value['status'] == 'complete':
            raise ValueError('Complete LIBERO recording has no video')
        return None
    if len(clips) != 1 or clips[0]['file'] != 'episode-0001.mp4':
        raise ValueError('Unexpected LIBERO episode video')
    video = artifact(directory / clips[0]['file'], output)
    if any(video[key] != clips[0][key] for key in ('sha256', 'size_bytes')):
        raise ValueError('LIBERO video bytes differ from the case manifest')
    return video


def collect(spec, *, exit_code):
    if exit_code != 0:
        raise ValueError(f'Native LIBERO evaluator failed (exit {exit_code})')
    output, config = Path(spec['cwd']), spec['configuration']
    path = output / 'native-result.json'
    ref = artifact(path, output)
    if ref['size_bytes'] > 64 * 1024**2:
        raise ValueError('Native LIBERO result exceeds its byte budget')
    result = json.loads(path.read_text())
    if (result.get('schema') != 'libero-vla-result.v1' or result.get('configuration') != config
            or result.get('policy_identity') != spec['policy_identity'] or result.get('status') != 'completed'
            or result.get('execution_errors') != 0 or result.get('requested_cases') != config['episodes']
            or result.get('completed_cases') != config['episodes']):
        raise ValueError('Native LIBERO result differs from its frozen invocation')
    tasks = result['tasks']
    if [row['task_id'] for row in tasks] != [row['task_id'] for row in config['inputs']['tasks']]:
        raise ValueError('Native LIBERO result changed task order or scope')
    count = config['episodes_per_task']
    cases, suites = [], []
    for task_index, task in enumerate(tasks):
        entry = resolve_task(task['task_id'])
        if (task['suite'] != entry['suite'] or task['native_task_id'] != entry['native_index']
                or task['status'] != 'completed' or task['execution_errors'] != 0
                or task['requested_cases'] != count or task['completed_cases'] != count
                or [row['episode_index'] for row in task['cases']] != list(range(count))):
            raise ValueError('Native LIBERO task or vector lane coverage differs')
        for row in task['cases']:
            first = row['first_success_step']
            if (type(row['success']) is not bool or type(row['steps']) is not int
                    or not 1 <= row['steps'] <= config['max_steps']
                    or (row['success'] and (type(first) is not int or first != row['steps']))
                    or (not row['success'] and row['steps'] != config['max_steps'])
                    or row.get('warmup_steps') != 10 or row.get('init_state_index') != row['episode_index']
                    or row.get('termination') != ('success' if row['success'] else 'horizon')
                    or (not row['success'] and first is not None)
                    or not re.fullmatch('[a-f0-9]{64}', row['initial_state_sha256'])):
                raise ValueError('Malformed native LIBERO case outcome')
        success = sum(row['success'] for row in task['cases']) / count
        if task['metrics'] != {'success': success}:
            raise ValueError('Native LIBERO task score differs from its counted lanes')
        if not suites or suites[-1]['suite'] != entry['suite']:
            suites.append({'suite': entry['suite'], 'task_ids': [], 'success_rates': []})
        suites[-1]['task_ids'].append(task['task_id'])
        suites[-1]['success_rates'].append(success)
        for row in task['cases']:
            if config['capture_video'] and row['media'] is None:
                raise ValueError('LIBERO case is missing its requested recording outcome')
            directory = output / f'task-{task_index:04d}' / f"episode-{row['episode_index']:04d}"
            video = _video(row['media'], directory, output, config['run_id'])
            cases.append({**row, 'task_id': task['task_id'], 'suite': entry['suite'], 'video': video})
    if result['suites'] != suites:
        raise ValueError('Native LIBERO suite scores differ from the task sequence')
    return {'benchmark_id': 'libero', 'status': 'completed', 'cases': cases, 'suites': suites,
            'metrics': {'success': sum(row['success'] for row in cases) / len(cases)},
            'metric_scope': 'selected_suite_tasks',
            'requested_cases': config['episodes'], 'completed_cases': len(cases), 'execution_errors': 0,
            'task_metrics': [{'task_id': row['task_id'], 'success': row['metrics']['success'],
                              'completed_cases': count, 'requested_cases': count} for row in tasks],
            'artifacts': {'native_result': ref}, 'policy_summary': result['policy_summary'],
            'video_decode_verified': False, 'official_score_comparable': False}
