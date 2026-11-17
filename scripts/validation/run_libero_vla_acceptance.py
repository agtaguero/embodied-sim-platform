"""Qualify an installed checkpoint and evaluate LIBERO through the public services.

Default: pi05-libero, all four suites, 40x50, videos and full readback. A smaller
explicit episode budget is custom validation and never a complete default score.
Uses a fresh isolated data root and the normal shared resource/cleanup lifecycle.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def fixture(manager, output):
    path = ROOT / '.local-data/vla-fixtures/libero10-task0-init0.npz'
    if path.exists():
        return
    from local_platform.native.environment import allowed_environment
    from local_platform.native.supervised_process import SupervisedProcess
    from local_platform.native.leases import execution_pass_fds
    with manager.compute_lock.claim('offline_validation', 'vla-observation-fixture', mode='gpu', workload='execution') as lease:
        with (output / 'fixture.log').open('w') as log:
            command = [str(ROOT / '.runtimes/envs/libero/bin/python'), '-c',
                "from local_platform.native.allocated_resources import configure_worker; configure_worker('egl'); "
                "import runpy; runpy.run_path('scripts/dev/create_vla_fixture.py', run_name='__main__')"]
            child = SupervisedProcess(command, receipt_path=output / 'fixture-cleanup.json',
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, pass_fds=execution_pass_fds(manager.compute_lock, lease),
                env=lease.child_environment(allowed_environment(PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE='1')))
            try:
                if child.wait(timeout=300): raise RuntimeError('Native fixture creation failed; see fixture.log')
            finally:
                child.stop_and_reap(timeout=30)


def run(args):
    from local_platform.runs.manager import Manager
    from local_platform.protocol_plans import ProtocolPlanService
    from local_platform.evaluation_protocols import get_protocol
    from local_platform.libero_execution.service import LiberoExecutionService, PROTOCOL_ID
    from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
    args.output.mkdir(parents=True, exist_ok=False)
    manager = Manager(args.output / 'data')
    raw_plans = ProtocolPlanService(manager.directory)
    native = LiberoExecutionService(manager, raw_plans, project=ROOT)
    _, plans, services = bind_evaluation_lifecycle(manager, raw_plans, libero_execution=native)
    service = services['libero_execution']
    manager.register_run_handler('libero_native', service)
    manager.compute_lock.start()
    report = {'passed': False, 'protocol_id': PROTOCOL_ID, 'model_key': args.model, 'episodes_per_task': args.episodes,
              'full_default_budget': args.model == 'pi05-libero' and args.episodes == 50, 'completed_suites': []}
    try:
        fixture(manager, args.output)
        model = manager.models.pretrained.submit(args.model)
        print(json.dumps({'phase':'qualifying_model','model_id':model['id']}), flush=True)
        manager.models.pretrained.execute(model['id'])
        model = manager.models.model(model['id'])
        if model['status'] != 'READY': raise RuntimeError(model.get('error'))
        report['model_id'] = model['id']
        report['model_manifest_sha256'] = model['manifest_sha256']
        selection = {'protocol_id': PROTOCOL_ID, 'expected_sha256': get_protocol(PROTOCOL_ID)['sha256']}
        if args.episodes != 50: selection['overrides'] = {'episodes':args.episodes}
        if args.model != 'pi05-libero': selection['groups'] = {'suite':['libero_10']}
        plan = plans.create({'name':'LIBERO VLA default acceptance', 'selection':selection})
        execution = service.create({'plan_id':plan['id'],'model_id':model['id']})
        report.update(execution_id=execution['id'], requested_cases=execution['requested_cases'])
        write(args.output / 'acceptance.json', report)
        service.enqueue_pending(execution['id'], {'wall_seconds':28800, 'startup_seconds':900})
        queued = [manager.queue.get_nowait() for _ in execution['streams']]
        # Every suite is queued independently. The resource pool determines
        # actual concurrency; this worker count is unrelated to physical GPUs.
        with ThreadPoolExecutor(max_workers=len(queued)) as pool:
            futures = {pool.submit(manager.execute, run_id): run_id for run_id in queued}
            for future in as_completed(futures):
                run_id = futures[future]
                future.result()
                run = manager.store.get(run_id)
                if run['status'] != 'succeeded':
                    service.cancel(execution['id'])
                    raise RuntimeError(f"Suite {run_id} failed: {run.get('error')}")
                report['completed_suites'].append({'run_id':run_id,'episodes':run['episodes']})
                write(args.output / 'acceptance.json', report)
                print(json.dumps({'phase':'suite_completed','run_id':run_id,'episodes':run['episodes']}), flush=True)
        complete_readback(manager, service, report, args.output)
    except BaseException as exc:
        report['error'] = str(exc)
        raise
    finally:
        write(args.output / 'acceptance.json', report)
        manager.close()
    print(json.dumps(report, ensure_ascii=False), flush=True)


def complete_readback(manager, service, report, output):
    from scripts.validation.readback_native_sequence import audit, readback_resources
    final = service.get(report['execution_id'])
    assert final['results_complete']
    assert final['default_score_complete'] == report['full_default_budget']
    assert not manager.execution_leases and manager.compute_lock.snapshot()['active_count'] == 0
    audits = []
    for stream in final['streams']:
        result = manager.directory / 'runs' / stream['run_id'] / 'native/platform-result.json'
        # The decoder requires both the CPU lease and its owned-process context.
        # All model/simulator work has ended before these offline audit leases.
        with readback_resources(output / ('readback-resources-'+stream['suite'])):
            checked = audit(result, execution_id=report['execution_id'], expected_cases=stream['requested_cases'],
                            ffmpeg=ROOT / '.runtimes/tools/bin/ffmpeg')
            write(output / ('readback-'+stream['suite']+'.json'), checked)
        audits.append({'suite':stream['suite'],'cases':checked['cases'],'decoded_frames':checked['decoded_frames']})
        print(json.dumps({'phase':'suite_readback_completed', **audits[-1]}), flush=True)
    report.pop('error', None)
    report.update(passed=True, result=final, readback=audits, cleanup_confirmed=True)


def readback_existing(args):
    """Explicitly audit a stopped completed campaign without rerunning episodes."""
    from local_platform.runs.manager import Manager
    from local_platform.protocol_plans import ProtocolPlanService
    from local_platform.libero_execution.service import LiberoExecutionService, PROTOCOL_ID
    report = json.loads((args.output / 'acceptance.json').read_text())
    if report['protocol_id'] != PROTOCOL_ID:
        raise ValueError('Readback requires a current LIBERO VLA acceptance campaign')
    manager = Manager(args.output / 'data')
    service = LiberoExecutionService(manager, ProtocolPlanService(manager.directory), project=ROOT)
    try:
        manager.compute_lock.start()
        service._verify(service._load(report['execution_id']))
        report['passed'] = False
        complete_readback(manager, service, report, args.output)
    except BaseException as exc:
        report.update(passed=False, error=str(exc))
        raise
    finally:
        write(args.output / 'acceptance.json', report)
        manager.close()
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--model',choices=['pi05-libero','oft-libero10','groot17-libero10'],default='pi05-libero')
    parser.add_argument('--episodes',type=int,default=50)
    parser.add_argument('--readback-only',action='store_true',help='Audit an existing stopped, fully completed campaign')
    args=parser.parse_args()
    if not 1 <= args.episodes <= 50: parser.error('episodes must be in 1..50')
    args.output=args.output.resolve()
    (readback_existing if args.readback_only else run)(args)


if __name__ == '__main__':
    main()
