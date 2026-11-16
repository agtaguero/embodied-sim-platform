"""Offline, durable 2-then-10 native validation of prepared LIBERO sources.

This supervisor never changes the HTTP gate. Interrupted work is resumed only
explicitly, with the existing finite candidate ledger and no live orphan worker.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import threading
import time

from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import digest, file_digest
from local_platform.generation.acceptance import ADMISSION_POLICY, MIN_FORMAL_EPISODES, admission_evidence_fields
from local_platform.generation.libero_registry_sources import PROVIDER, definition, source_identity
from local_platform.generation.contracts import GenerationRequest
from local_platform.data_assets.transfers import exclusive, ordinary_directory
from local_platform.execution_capacity import ExecutionCapacity
from local_platform.execution_capacity.configuration import dispatch_workers

ROOT = Path(__file__).resolve().parents[2]
GIB = 1024**3
EVIDENCE_REASON = '该任务／方法／后端尚未完成当前版本的完整轨迹生成验收'


def validation_identity():
    paths = ['local_platform/generation_control/libero_registry_validation.py',
             'local_platform/generation/acceptance.py',
             'scripts/validation/validate_libero_registry.py',
             'scripts/validation/audit_libero_source_replay.py',
             'scripts/validation/validate_source_replay.py',
             'scripts/validation/validate_generation_capability.py']
    return digest({name:file_digest(ROOT/name) for name in paths})


def selected_recipe(source_id, *, catalog=None):
    if catalog is None:
        from local_platform.generation.catalog import get_catalog
        catalog = get_catalog({}, refresh=True)
    matches = [r for r in catalog['items'] if r.get('official_source_id') == source_id and r['provider'] == PROVIDER]
    if len(matches) != 1:
        raise ValueError('Expected exactly one registered source recipe')
    recipe = matches[0]
    if not recipe['available'] and recipe.get('reason') != EVIDENCE_REASON:
        raise ValueError('Source/runtime/asset admission failed: '+str(recipe.get('reason')))
    # Only the evidence gate is bypassed in this isolated validation supervisor.
    return dict(recipe, available=True, reason='')


def make_plan(source_ids, runtime_root, directory, *, max_attempts=2, max_execution_seconds=86400,
              minimum_free_bytes=100*GIB, other_reserved_bytes=79*GIB, pending_source_bytes=8*GIB,
              workers=None):
    from local_platform.generation.catalog import get_catalog
    ids = list(source_ids)
    if not ids or len(set(ids)) != len(ids) or type(max_attempts) is not int or not 1 <= max_attempts <= 2:
        raise ValueError('Select unique sources and one or two bounded attempts per phase')
    if any(type(n) is not int or n < 0 for n in (max_execution_seconds,minimum_free_bytes,other_reserved_bytes,pending_source_bytes)):
        raise ValueError('Validation budgets must be nonnegative integers')
    if workers is not None and (type(workers) is not int or workers < 1):
        raise ValueError('Validation workers must be a positive integer or automatic')
    runtime_root, directory = Path(runtime_root).resolve(), Path(directory).absolute()
    if directory == runtime_root/'.local-data' or (directory/'platform.sqlite3').exists():
        raise ValueError('Validation must use a dedicated directory, never live platform data')
    if directory.exists() and any(directory.iterdir()):
        raise ValueError('A new validation plan requires an empty dedicated directory')
    os.environ['SIM_PLATFORM_RUNTIME_ROOT'] = str(runtime_root)
    catalog = get_catalog({},refresh=True)
    rows = []
    for source_id in ids:
        current = source_identity(source_id,runtime_root,fresh=True)
        selected = selected_recipe(source_id,catalog=catalog)
        if selected['execution']['official_source'] != current:
            raise ValueError('Catalog source identity differs from full verification')
        count = len(current['episodes']); steps = max(e['steps'] for e in current['episodes'])
        if count < 20 or steps > 2000:
            raise ValueError('Registry batch requires at least 20 finite sources with at most 2000 steps')
        requests = {}
        for phase,target,candidates,seconds,bytes_ in [('small',2,min(8,count),600,128*1024**2),('formal',MIN_FORMAL_EPISODES,count,2400,512*1024**2)]:
            requests[phase] = GenerationRequest.model_validate(dict(recipe_id=selected['id'],target_episodes=target,
                max_candidates=candidates,max_steps=steps,max_wall_seconds=seconds,max_bytes=bytes_,seed=42,split='TRAIN')).model_dump()
        rows.append(dict(source_id=source_id,recipe_id=selected['id'],identity_sha256=selected['identity_sha256'],
                         official_source_sha256=digest(current),requests=requests))
    execution_seconds = sum(r['max_wall_seconds']+120 for row in rows for r in row['requests'].values())*max_attempts
    if execution_seconds > max_execution_seconds:
        raise ValueError('Native attempt reservations exceed total execution-time budget')
    # Each attempt retains worker episodes, publication copies, and the final
    # published dataset. Interrupted attempts also remain; reserve all three
    # physical copies for every permitted attempt, not only active workers.
    output_bytes = sum(3*(r['max_bytes']+16*1024**2) for row in rows for r in row['requests'].values())*max_attempts
    required = minimum_free_bytes+other_reserved_bytes+pending_source_bytes+output_bytes
    if shutil.disk_usage(runtime_root).free < required:
        raise ValueError('Validation output reservation violates the disk floor')
    plan = dict(schema_version='generation-libero-validation-plan.v1',created_at=datetime.now(timezone.utc).isoformat(),
        runtime_root=str(runtime_root),directory=str(directory),sources=rows,validation_code_sha256=validation_identity(),
        acceptance_policy=ADMISSION_POLICY,
        limits=dict(workers=workers,max_attempts=max_attempts,max_execution_seconds=max_execution_seconds,
                    reserved_execution_seconds=execution_seconds,output_reserved_bytes=output_bytes,
                    minimum_free_bytes=minimum_free_bytes,other_reserved_bytes=other_reserved_bytes,pending_source_bytes=pending_source_bytes),
        scope='Finite original source replay, same TRAIN families; no scene augmentation; installation is not admission.')
    plan['sha256'] = digest(plan)
    return plan


def orphan_workers(directory, *, proc=Path('/proc')):
    """Never resume while a killed supervisor's worker can still write this tree."""
    directory = Path(directory).resolve()
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            argv = (entry/'cmdline').read_bytes().decode(errors='replace').split('\0')
        except (FileNotFoundError,ProcessLookupError):
            continue
        if '--output-dir' not in argv or '--spec' not in argv:
            continue
        for flag in ('--output-dir','--spec'):
            index = argv.index(flag)+1
            if index < len(argv) and Path(argv[index]).is_absolute() and Path(argv[index]).resolve().is_relative_to(directory):
                found.append(int(entry.name)); break
    return found


def recover_plan_and_job(service, request, key, *, resume_interrupted, max_attempts):
    """Repair write-before-idempotency-key crashes using the actual service ledger."""
    plans = [read_json(p) for p in (service.root/'plans').glob('*.json')]
    if len(plans) > 1 or any(p['request'] != request for p in plans):
        raise ValueError('Validation phase has ambiguous or changed generation plans')
    plan = plans[0] if plans else service.create_plan(request,key=key)
    service._verify_plan(plan)
    jobs = service.list_jobs()['items']
    if any(job['plan_id'] != plan['id'] for job in jobs):
        raise ValueError('Validation phase contains another plan execution')
    if not jobs:
        return plan,service.submit(plan['id'],key=key)
    roots = [j for j in jobs if not j.get('retry_of')]
    children = {j['retry_of']:j for j in jobs if j.get('retry_of')}
    if len(roots) != 1 or len(children) != len(jobs)-1 or len(jobs) > max_attempts:
        raise ValueError('Validation attempt chain is ambiguous or over budget')
    job,seen = roots[0],set()
    while job['id'] in children:
        if job['id'] in seen:
            raise ValueError('Validation attempt cycle')
        seen.add(job['id']); job = children[job['id']]
    if len(seen)+1 != len(jobs):
        raise ValueError('Validation attempt chain is disconnected')
    if job['status'] == 'interrupted' and resume_interrupted:
        if len(jobs) >= max_attempts:
            raise ValueError('Interrupted validation exhausted its frozen attempt budget')
        job = service.retry(job['id'],key=key+'-resume-'+str(len(jobs)))
    return plan,job


def run_phase(row, phase, root, *, resume_interrupted, max_attempts, stop, capacity):
    from local_platform.generation_control.service import GenerationService, TERMINAL
    from scripts.validation.validate_generation_capability import ValidationManager,check_dataset
    from scripts.validation.audit_libero_source_replay import audit
    directory = root/row['source_id']/phase
    directory.mkdir(parents=True,exist_ok=True)
    if orphan_workers(directory):
        raise ValueError('An orphan worker still owns this validation phase; preserved without resubmission')
    def catalog():
        recipe = selected_recipe(row['source_id'])
        if recipe['identity_sha256'] != row['identity_sha256'] or digest(recipe['execution']['official_source']) != row['official_source_sha256']:
            raise ValueError('Native/source identity changed after validation plan freeze')
        return {'items':[recipe],'coverage':[]}
    capacity.assert_owner()
    service = GenerationService(ValidationManager(directory, capacity=capacity),catalog)
    report = None
    try:
        service.start()
        plan,job = recover_plan_and_job(service,row['requests'][phase],phase,
            resume_interrupted=resume_interrupted,max_attempts=max_attempts)
        report_path = directory/('validation-'+job['id']+'.json')
        if report_path.exists():
            report = read_json(report_path)
            if report.get('status') == 'passed' or report.get('admission_status') == 'accepted_partial':
                dataset = service.dataset_directory(job['dataset_id'])
                if report.get('admission_status') == 'accepted_partial':
                    check_dataset(dataset, allow_partial=True)
                else:
                    check_dataset(dataset)
                audit(dataset)
            return report
        deadline = time.monotonic()+row['requests'][phase]['max_wall_seconds']+120
        previous = None
        while job['status'] not in TERMINAL:
            if stop.is_set():
                # close() owns this supervisor interruption: it terminates the
                # worker and persists interrupted, retaining bounded retry.
                raise InterruptedError('Validation supervisor interrupted; finite candidate ledger retained')
            if time.monotonic() >= deadline:
                service.cancel(job['id'])
                raise TimeoutError('Validation supervisor exhausted its frozen wall budget')
            progress = (job['status'],job['attempted_candidates'],job['accepted_episodes'])
            if progress != previous:
                print({'source_id':row['source_id'],'phase':phase,'status':progress[0],'attempted':progress[1],'accepted':progress[2]},flush=True)
                previous = progress
            stop.wait(.5); job = service.job(job['id'])
        report = dict(schema_version='generation-capability-validation.v1',status='failed',recipe_id=row['recipe_id'],
            identity_sha256=row['identity_sha256'],execution=plan['execution'],plan_id=plan['id'],plan_sha256=plan['sha256'],
            worker_code_sha256=plan['worker_code_sha256'],generation_id=job['id'],job_status=job['status'],
            attempted_candidates=job['attempted_candidates'],accepted_episodes=job['accepted_episodes'],
            rejected_candidates=job['rejected_candidates'],stopped_reason=job.get('stopped_reason'),
            candidate_results=service._candidates(job['id']),gate_modified=False)
        partial = phase == 'formal' and job['status'] == 'partial' and job['accepted_episodes'] > 0
        native_error = any(item.get('reason') == 'native_execution_error' for item in report['candidate_results'])
        if ((job['status'] == 'succeeded' or partial) and job.get('dataset_id')
                and not job.get('error') and not native_error):
            dataset = service.dataset_directory(job['dataset_id'])
            report.update(check_dataset(dataset, allow_partial=True) if partial else check_dataset(dataset))
            audit_report = audit(dataset)
            if report['accepted_episodes'] != job['accepted_episodes']:
                raise ValueError('Readback count differs from the native job')
            if not partial and report['accepted_episodes'] != row['requests'][phase]['target_episodes']:
                raise ValueError('Native validation did not meet its exact target')
            audit_path = directory/('audit-'+job['id']+'.json')
            atomic_json(audit_path,audit_report)
            report.update(status='partial' if partial else 'passed',audit=str(audit_path),audit_sha256=file_digest(audit_path),dataset_directory=str(dataset))
            report['validation_scope'] = 'formal' if phase == 'formal' else 'diagnostic'
            if phase == 'formal':
                admission = admission_evidence_fields(report['accepted_episodes'], row['requests'][phase]['target_episodes'],
                    shortfall_reason=job.get('stopped_reason') or 'target_not_reached')
                report.update({key:value for key,value in admission.items() if key != 'status'})
                report['admission_status'] = admission['status']
        else:
            report['error'] = job.get('error') or 'Validation did not meet its complete native target: '+job['status']
        atomic_json(report_path,report)
        return report
    finally:
        service.close()


def apply_plan(plan, *, resume_interrupted=False):
    if (plan.get('schema_version') != 'generation-libero-validation-plan.v1' or
            plan.get('sha256') != digest({k:v for k,v in plan.items() if k!='sha256'}) or
            plan.get('validation_code_sha256') != validation_identity() or
            plan.get('acceptance_policy') != ADMISSION_POLICY):
        raise ValueError('Validation plan or supervisor code changed')
    limits = plan['limits']
    if (any(type(n) is not int or n < 0 for key,n in limits.items() if key != 'workers') or
            limits['workers'] is not None and (type(limits['workers']) is not int or limits['workers'] < 1) or
            not 1 <= limits['max_attempts'] <= 2 or not plan['sources'] or
            len({row['source_id'] for row in plan['sources']}) != len(plan['sources'])):
        raise ValueError('Invalid validation selection or budget')
    for row in plan['sources']:
        definition(row['source_id'])
        if set(row['requests']) != {'small','formal'}:
            raise ValueError('Validation must retain both small and formal phases')
        for phase,target,seconds,bytes_ in [('small',2,600,128*1024**2),('formal',MIN_FORMAL_EPISODES,2400,512*1024**2)]:
            request = row['requests'][phase]
            if (GenerationRequest.model_validate(request).model_dump() != request or request['recipe_id'] != row['recipe_id'] or
                    request['target_episodes'] != target or request['max_wall_seconds'] != seconds or request['max_bytes'] != bytes_ or
                    request['split'] != 'TRAIN' or request['seed'] != 42 or request['source_dataset_id'] is not None or
                    not target <= request['max_candidates'] <= (8 if phase=='small' else 50) or not 1 <= request['max_steps'] <= 2000):
                raise ValueError('Validation request differs from the bounded registry policy')
    required_seconds = sum(r['max_wall_seconds']+120 for row in plan['sources'] for r in row['requests'].values())*limits['max_attempts']
    required_output = sum(3*(r['max_bytes']+16*1024**2) for row in plan['sources'] for r in row['requests'].values())*limits['max_attempts']
    if (limits['reserved_execution_seconds'] != required_seconds or required_seconds > limits['max_execution_seconds'] or
            limits['output_reserved_bytes'] != required_output):
        raise ValueError('Validation attempt reservations differ from frozen requests')
    os.environ['SIM_PLATFORM_RUNTIME_ROOT'] = plan['runtime_root']
    directory = Path(plan['directory'])
    # Validate every existing component, not only the final leaf.
    root = ordinary_directory(directory.anchor,str(directory.relative_to(directory.anchor)))
    state_path = root/'state.json'
    if state_path.is_symlink():
        raise ValueError('Validation state must not be a symlink')
    with exclusive(root/'validation.lock'):
        state = read_json(state_path) if state_path.exists() else dict(schema_version='generation-libero-validation-state.v1',plan_sha256=plan['sha256'],sources={})
        if state.get('plan_sha256') != plan['sha256']:
            raise ValueError('Validation directory belongs to another plan')
        lock = threading.RLock(); stop = threading.Event()
        capacity = ExecutionCapacity(root).start()
        def run(row):
            try:
                with lock:
                    entry = state['sources'].setdefault(row['source_id'],{})
                    entry['current_status'] = 'running'
                    entry.pop('error',None)
                    atomic_json(state_path,state)
                for phase in ('small','formal'):
                    if stop.is_set():
                        raise InterruptedError('Batch supervisor interrupted')
                    required = sum(limits[key] for key in ('minimum_free_bytes','other_reserved_bytes','pending_source_bytes','output_reserved_bytes'))
                    if shutil.disk_usage(plan['runtime_root']).free < required:
                        raise ValueError('Validation disk reservation/floor is no longer available')
                    report = run_phase(row,phase,root,resume_interrupted=resume_interrupted,
                                       max_attempts=limits['max_attempts'],stop=stop,capacity=capacity)
                    with lock:
                        state['sources'].setdefault(row['source_id'],{})[phase] = report
                        atomic_json(state_path,state)
                    if report['status'] != 'passed' and not (phase == 'formal' and report.get('admission_status') == 'accepted_partial'):
                        with lock:
                            entry['current_status'] = 'failed'
                            atomic_json(state_path,state)
                        return
                with lock:
                    entry['current_status'] = report.get('admission_status', 'passed')
                    atomic_json(state_path,state)
            except Exception as exc:
                with lock:
                    state['sources'].setdefault(row['source_id'],{}).update(current_status='failed',error=str(exc))
                    atomic_json(state_path,state)
        state['status'] = 'running'; atomic_json(state_path,state)
        pool = None
        try:
            workers = limits['workers'] or dispatch_workers(capacity.snapshot(), 'execution')
            pool = ThreadPoolExecutor(max_workers=min(len(plan['sources']),workers))
            futures = [pool.submit(run,row) for row in plan['sources']]
            for future in futures:
                future.result()
        except BaseException:
            stop.set()
            raise
        finally:
            if pool is not None:
                pool.shutdown(wait=True,cancel_futures=True)
            if capacity.snapshot()['active_count']:
                raise RuntimeError('Validation workers still own resources; capacity ownership is retained')
            capacity.close()
            passed = all(state['sources'].get(row['source_id'],{}).get('current_status')=='passed' for row in plan['sources'])
            admitted = all(state['sources'].get(row['source_id'],{}).get('current_status') in {'passed','accepted_partial'} for row in plan['sources'])
            state['status'] = 'completed' if passed else 'accepted_partial' if admitted else 'partial'
            atomic_json(state_path,state)
        evidence = {'schema_version':'generation-capability-evidence.v1','recipes':{}}
        for row in plan['sources']:
            report = state['sources'].get(row['source_id'],{}).get('formal',{})
            if (state['sources'].get(row['source_id'],{}).get('current_status') in {'passed','accepted_partial'}
                    and (report.get('status') == 'passed' or report.get('admission_status') == 'accepted_partial')):
                evidence['recipes'][row['recipe_id']] = {key:report[key] for key in ('identity_sha256','accepted_episodes','generation_id','plan_sha256','dataset_sha256','commands','worker_code_sha256')}
                evidence['recipes'][row['recipe_id']].update(admission_evidence_fields(report['accepted_episodes'],
                    row['requests']['formal']['target_episodes'], shortfall_reason=report.get('stopped_reason') or 'target_not_reached'))
                evidence['recipes'][row['recipe_id']]['report'] = str(root/row['source_id']/'formal'/('validation-'+report['generation_id']+'.json'))
        atomic_json(root/'evidence-for-review.json',evidence)
        return state
