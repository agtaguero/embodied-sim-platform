#!/usr/bin/env python3
"""Exercise native runs and preview artifacts through an isolated local API."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.validation.http_client import PlatformHTTP


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8081')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--benchmark', action='append')
    parser.add_argument('--auth-token-file', type=Path, help='Access token file for the target platform instance')
    args = parser.parse_args()
    if args.url.rstrip('/') != 'http://127.0.0.1:8081':
        parser.error('Use the isolated local acceptance service on port 8081')
    client = PlatformHTTP(args.url, args.auth_token_file)
    args.output.mkdir(parents=True, exist_ok=False)

    def request(path, data=None, method=None):
        with client.open('/api' + path, body=data, headers={'Idempotency-Key': str(uuid.uuid4())},
                         method=method, timeout=60) as response:
            return json.load(response)

    requested = set(args.benchmark or ())
    catalog = request('/benchmarks?refresh=true')['items']
    report = {'scope': 'HTTP native execution, frozen provenance and actual JPEG previews; not policy evaluation',
              'service': request('/health'), 'requested_benchmarks': sorted(requested),
              'missing_benchmarks': sorted(requested - {b['id'] for b in catalog}),
              'runs': [], 'unavailable': [], 'completed': False, 'passed': False}
    for benchmark in catalog:
        if requested and benchmark['id'] not in requested:
            continue
        ready = [task for task in benchmark['tasks'] if task['available']]
        if not ready:
            reasons = [backend['reason'] for backend in benchmark['backends'] if backend.get('reason')]
            report['unavailable'].append({'id': benchmark['id'], 'reason': ' / '.join(reasons) or 'No available task'})
            continue
        preferred = {'robocasa': 'DrinkwareConsolidation', 'maniskill': 'PickCube-v1',
                     'robotwin': 'stack_blocks_two', 'libero': 'libero_spatial'}
        task = next((task for task in ready if task['id'] == preferred.get(benchmark['id']) or
                     task.get('suite') == preferred.get(benchmark['id'])), ready[0])
        payload = {'benchmark_id': benchmark['id'], 'task_id': task['id'],
                   'backend_id': benchmark['backends'][0]['id'], 'policy_id': 'zero',
                   'episodes': 1, 'max_steps': 2, 'seed': 0, 'capture_mode': 'preview', 'max_wall_seconds': 180}
        if benchmark['id'] == 'simpler':
            task = next(task for task in ready if any(p['suite'] == 'bridge' for p in task.get('protocol_presets', [])))
            payload.update(task_id=task['id'], simpler_preset=next(p['id'] for p in task['protocol_presets'] if p['suite'] == 'bridge'))
        run = request('/runs', payload)
        deadline = time.monotonic() + 240
        while run['status'] not in {'succeeded', 'failed', 'cancelled'} and time.monotonic() < deadline:
            time.sleep(.5)
            run = request('/runs/' + run['id'])
        entry = {'id': run['id'], 'request': payload, 'status': run['status'], 'error': run.get('error')}
        report['runs'].append(entry)
        if run['status'] == 'succeeded':
            result = run['result']
            assert result['provenance']['is_mock'] is False
            assert result['provenance']['task_manifest_sha256'] == benchmark['manifest_sha256']
            assert result['provenance']['task'] == payload['task_id']
            media = request('/runs/' + run['id'] + '/media')
            with client.open('/api/runs/' + run['id'] + '/artifacts/preview.jpg') as response:
                frame = response.read()
            assert frame.startswith(b'\xff\xd8') and len(frame) > 1000
            (args.output / (benchmark['id'] + '.jpg')).write_bytes(frame)
            entry.update(episodes=result['episodes'], provenance=result['provenance'], media=media,
                         preview_sha256=hashlib.sha256(frame).hexdigest(), preview_bytes=len(frame))
        elif run['status'] not in {'failed', 'cancelled'}:
            request('/runs/' + run['id'] + '/cancel', {})
            entry['error'] = 'HTTP acceptance timeout; run cancelled'
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(benchmark['id'], run['id'], run['status'], flush=True)
    runs = report['runs']
    finished = {run['request']['benchmark_id'] for run in runs if run['status'] in {'succeeded', 'failed', 'cancelled'}}
    report['completed'] = bool(runs) and requested <= finished and all(
        run['request']['benchmark_id'] in finished for run in runs)
    report['passed'] = report['completed'] and all(run['status'] == 'succeeded' for run in runs)
    if not runs:
        report['error'] = 'No native benchmark ran'
    (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return int(not report['passed'])


if __name__ == '__main__':
    raise SystemExit(main())
