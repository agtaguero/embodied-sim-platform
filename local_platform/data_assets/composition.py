"""Durable CPU composition, frozen parent identities, and recoverable publication."""
from __future__ import annotations

from local_platform.persistence.business_queue import notify_submission
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading

from fastapi import HTTPException

from local_platform.persistence.domain import local_statement
from .models import CompositionPreview, CompositionPublish
from .registry import canonical
from .service import identifier, now
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.data_assets.manifest import read_manifest
from local_platform.native.content import digest, safe_path
from local_platform.execution_capacity.configuration import dispatch_workers
from local_platform.worker_resources import DispatchPool, remote_dispatch_limit, cpu_lease, reap_process
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = {'QUEUED', 'RUNNING', 'PUBLISHING'}


class DatasetCompositionService:
    def __init__(self, assets, bridge):
        self.assets, self.bridge, self.generation = assets, bridge, bridge.generation
        self.lock = self.generation.lock
        self.root = self.generation.root.parent / 'data-asset-compositions'
        self.root.mkdir(parents=True, exist_ok=True)
        self.queue, self.stop = queue.Queue(), threading.Event()
        self.thread = self.lease = self.dispatch_pool = None
        self.capacity = self.generation.manager.compute_lock
        self.processes = {}
        self.pending_leases = {}
        self.pending_scratch = {}
        self.pending_previews = {}
        self.supervision = self.root / 'supervision'
        self.supervision.mkdir(exist_ok=True)
        with assets.repository.transaction() as db:
            local_statement(db, '''CREATE TABLE IF NOT EXISTS composition_operations (
                id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE,
                request_sha256 TEXT NOT NULL, record TEXT NOT NULL)''')
        assets.compositions = self
        bridge.compositions = self

    def _get(self, db, operation_id):
        row = db.execute('SELECT record FROM composition_operations WHERE id=?', (operation_id,)).fetchone()
        if row is None:
            raise HTTPException(404, '数据组合操作不存在')
        return json.loads(row[0])

    def _save(self, db, record, **changes):
        value = dict(record, **changes, updated_at=now())
        db.execute('UPDATE composition_operations SET record=? WHERE id=?', (canonical(value), record['id']))
        return value

    def operation(self, operation_id):
        with self.assets.repository.lock:
            return self._get(self.assets.repository.db, operation_id)

    def _native_proof(self, db, manifest, visited):
        if manifest.get('native_success_verified') is not True:
            raise HTTPException(409, '组合只接受平台原生成功数据；导入格式通过不能升级为原生成功')
        composition = manifest.get('composition')
        if composition:
            operation = self._get(db, composition.get('operation_id'))
            if (operation['status'] != 'READY' or operation.get('dataset_id') != manifest['id']
                    or operation.get('manifest_sha256') != manifest['sha256']
                    or operation['preview']['preview_sha256'] != composition.get('preview_sha256')):
                raise HTTPException(409, '父组合缺少完成的持久发布证据')
            for frozen in operation['preview']['parents']:
                if self._parent(db, frozen['version_id'], visited) != frozen:
                    raise HTTPException(409, '父组合的来源证据已变化')
            return {'kind': 'COMPOSITION', 'operation_id': operation['id'], 'preview_sha256': composition['preview_sha256']}
        job_id = manifest.get('generation_id')
        if not job_id:
            raise HTTPException(409, '托管数据缺少平台原生生成账本，不能仅凭成功声明组合')
        try:
            job = self.generation.job(job_id)
            plan = self.generation.plan(job['plan_id'])
            candidates = self.generation._candidates(job_id)
            if (job.get('status') not in {'succeeded', 'partial'} or job.get('dataset_id') != manifest['id']
                    or plan.get('sha256') != manifest.get('plan_sha256')
                    or plan.get('sha256') != digest({key: value for key, value in plan.items() if key != 'sha256'})):
                raise ValueError('generation identity differs')
            evidence = []
            for entry in manifest['episodes']:
                candidate = next((item for item in candidates if item.get('candidate_id') == entry['candidate_id']), None)
                if candidate is None or candidate.get('status') != 'accepted':
                    raise ValueError('missing accepted candidate')
                original = read_json(safe_path(self.generation._job_dir(job_id), candidate['episode_path']))
                published = read_json(safe_path(self.generation.dataset_directory(manifest['id']), entry['path']))
                if (original.get('sha256') != digest({key: value for key, value in original.items() if key != 'sha256'})
                        or original.get('quality', {}).get('accepted') is not True
                        or original.get('quality', {}).get('native_success') is not True
                        or original.get('provenance', {}).get('external_quality_claim')
                        or any(original.get(key) != published.get(key) for key in
                               ('task_id', 'profile', 'array_sha256', 'T', 'quality', 'provenance'))):
                    raise ValueError('native candidate evidence differs')
                evidence.append({'candidate_id': candidate['candidate_id'], 'metadata_sha256': original['sha256'],
                                 'report_sha256': digest(candidate)})
            return {'kind': 'GENERATION', 'generation_id': job_id, 'plan_sha256': plan['sha256'],
                    'candidates_sha256': digest(evidence)}
        except (OSError, KeyError, ValueError, HTTPException) as exc:
            raise HTTPException(409, '原生成功证据缺失或与平台候选账本、计划及轨迹摘要不一致') from exc

    def _parent(self, db, version_id, visited=None):
        visited = set() if visited is None else visited
        if version_id in visited or len(visited) > 32:
            raise HTTPException(409, '组合父链循环或超过32层')
        visited = visited | {version_id}
        version = self.assets._version(db, version_id)
        if version['archived'] or 'managed_binding' not in version:
            raise HTTPException(409, '只能选择未归档的托管数据版本')
        binding = version['managed_binding']
        manifest = read_manifest(self.generation.dataset_directory(binding['dataset_id']))
        if manifest['sha256'] != binding['manifest_sha256'] or manifest['id'] != binding['dataset_id']:
            raise HTTPException(409, '父版本绑定的清单摘要已变化')
        return {'version_id': version_id, 'dataset_id': binding['dataset_id'],
                'descriptor_sha256': version['descriptor_sha256'], 'manifest_sha256': manifest['sha256'],
                'native_evidence': self._native_proof(db, manifest, visited)}

    @contextmanager
    def _inputs(self, spec, execution_lease):
        owner = identifier('preview')
        with self.lock, self.assets.repository.transaction() as db:
            try:
                parents = [self._parent(db, version) for version in dict.fromkeys(item['version_id'] for item in spec['selections'])]
            except (OSError, KeyError, ValueError) as exc:
                raise HTTPException(409, '父数据集文件缺失或身份无效') from exc
            for parent in parents:
                db.execute('INSERT INTO external_references VALUES (?,?,?)',
                           (parent['version_id'], 'DATASET_COMPOSITION_PREVIEW', owner))
        try:
            yield dict(spec, parents=parents, dataset_root=str(self.generation.datasets))
            with self.lock, self.assets.repository.lock:
                if any(self._parent(self.assets.repository.db, parent['version_id']) != parent for parent in parents):
                    raise HTTPException(409, '组合读取期间父版本发生变化')
        finally:
            with self.lock:
                if execution_lease.id in self.processes:
                    self.pending_previews[execution_lease.id] = owner
                else:
                    with self.assets.repository.transaction() as db:
                        db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?', ('DATASET_COMPOSITION_PREVIEW', owner))

    def _worker(self, request, directory, execution_lease):
        if getattr(execution_lease, 'remote', False):
            from local_platform.cluster_execution.runner import stage_tree
            portable, inputs = dict(request), {}
            for parent in request['parents']:
                dataset_id = parent['dataset_id']
                inputs.update(stage_tree(Path(request['dataset_root']) / dataset_id, 'datasets/' + dataset_id))
            portable['dataset_root'] = {'$input': 'datasets'}
            if request.get('mode') == 'publish':
                portable.update(output_root={'$output': 'datasets'}, staging={'$output': 'episodes-staging'})
            with execution_lease.run('cli.data_composition',
                {'request': portable, 'result_path': {'$output': 'response.json'}}, inputs=inputs, timeout=120) as result:
                response = result.json('response.json', 1024**2)
                if not response.get('ok'):
                    raise HTTPException(409, str(response.get('error') or '组合远程执行失败')[:500])
                if request.get('mode') == 'publish':
                    destination = Path(request['output_root']) / request['dataset_id']
                    if destination.exists():
                        if read_manifest(destination) != response['result']:
                            raise HTTPException(409, '组合发布位置被另一内容占用')
                        result.verify_tree('datasets/' + request['dataset_id'], destination)
                    else:
                        result.copy_tree('datasets/' + request['dataset_id'], destination)
                execution_lease.assert_current()
                return response['result']
        directory.mkdir(parents=True, exist_ok=True)
        request_file, response_file = directory / 'request.json', directory / 'response.json'
        atomic_json(request_file, request)
        response_file.unlink(missing_ok=True)
        environment = execution_lease.child_environment(allowed_environment(PYTHONPATH=str(ROOT)))
        with self.lock:
            if self.stop.is_set():
                raise HTTPException(409, '组合服务正在停止')
            execution_lease.assert_current()
            process = SupervisedProcess([sys.executable, '-m', 'local_platform.data_assets.composition_worker',
                                        str(request_file), str(response_file)], cwd=ROOT, env=environment,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                                       receipt_path=self.supervision / (identifier('cleanup') + '.json'), discard_receipt=True,
                                       started=lambda child: self.processes.__setitem__(execution_lease.id, child),
                                       pass_fds=execution_lease.pass_fds)
            self.processes[execution_lease.id] = process
        try:
            process.wait(timeout=120)
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(409, '组合CPU执行超过120秒预算') from exc
        finally:
            reap_process(process)
            with self.lock:
                self.processes.pop(execution_lease.id, None)
        execution_lease.assert_current()
        if not response_file.is_file():
            raise HTTPException(409, '组合CPU校验中断或超出资源预算')
        response = read_json(response_file)
        if not response.get('ok') or process.returncode:
            # Known validation explanations only; arbitrary filesystem errors stay private.
            error = response.get('error', '')
            safe = error if error.startswith(('父', '选择', '一次', '轨迹', '组合', '所选', '必须', '冻结', '发布', '读取')) else '源数据校验失败或发布中断'
            raise HTTPException(409, safe)
        return response['result']

    def preview(self, request):
        spec = CompositionPreview.model_validate(request).model_dump()
        with cpu_lease(self.capacity, 'composition_preview', identifier('preview'), cancel=self.stop, pending=self.pending_leases) as execution_lease:
            with self._inputs(spec, execution_lease) as inputs:
                temporary = Path(tempfile.mkdtemp(prefix='preview-', dir=self.root))
                try:
                    result = self._worker(inputs, temporary, execution_lease)
                    execution_lease.assert_current()
                    return result
                finally:
                    with self.lock:
                        if execution_lease.id in self.processes:
                            self.pending_scratch[execution_lease.id] = temporary
                        else:
                            shutil.rmtree(temporary)

    def publish(self, request, key):
        spec = CompositionPublish.model_validate(request).model_dump()
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise HTTPException(422, '发布组合需要1–128字符的 Idempotency-Key')
        with self.assets.repository.lock:
            row = self.assets.repository.db.execute('SELECT * FROM composition_operations WHERE idempotency_key=?', (key,)).fetchone()
            if row:
                if row['request_sha256'] != digest(spec):
                    raise HTTPException(409, '同一幂等键不能用于不同组合请求')
                return json.loads(row['record'])
        # Freeze verified inputs before reserving publication; never accept a client path or manifest.
        preview = self.preview({k: v for k, v in spec.items() if k != 'preview_sha256'})
        if preview['preview_sha256'] != spec['preview_sha256']:
            raise HTTPException(409, '预览摘要已变化，请重新预览')
        with self.lock, self.assets.repository.transaction() as db:
            row = db.execute('SELECT * FROM composition_operations WHERE idempotency_key=?', (key,)).fetchone()
            if row:
                if row['request_sha256'] != digest(spec):
                    raise HTTPException(409, '同一幂等键不能用于不同组合请求')
                return json.loads(row['record'])
            if any(self._parent(db, parent['version_id']) != parent for parent in preview['parents']):
                raise HTTPException(409, '父版本或原生证据在预览后发生变化')
            active = sum(json.loads(row[0])['status'] in ACTIVE for row in db.execute('SELECT record FROM composition_operations'))
            cluster = getattr(self.capacity, 'cluster_execution', None)
            limit = (remote_dispatch_limit(cluster) if cluster is not None
                     else dispatch_workers(self.capacity.snapshot()))
            if active >= limit:
                raise HTTPException(429, f'组合队列已达调度器{limit}项预算')
            operation_id = identifier('composition')
            record = {'id': operation_id, 'status': 'QUEUED', 'created_at': now(), 'updated_at': now(),
                      'name': spec['name'], 'dataset_id': 'dataset-' + operation_id, 'preview': preview, 'error': None}
            db.execute('INSERT INTO composition_operations VALUES (?,?,?,?)', (operation_id, key, digest(spec), canonical(record)))
            for parent in preview['parents']:
                db.execute('INSERT INTO external_references VALUES (?,?,?)', (parent['version_id'], 'DATASET_COMPOSITION', operation_id))
        notify_submission(self.queue, operation_id, self.capacity)
        return record

    def retry(self, operation_id):
        with self.lock, self.assets.repository.transaction() as db:
            operation = self._get(db, operation_id)
            if operation['status'] == 'READY':
                return operation
            if operation['status'] != 'PUBLISHING' or not operation.get('error'):
                raise HTTPException(409, '只有已发布文件但关联中断的组合可以恢复')
            operation = self._save(db, operation, status='QUEUED', error=None)
        notify_submission(self.queue, operation_id, self.capacity)
        return operation

    def validate_publication(self, db, manifest):
        composition = manifest.get('composition', {})
        operation = self._get(db, composition.get('operation_id'))
        preview = operation['preview']
        if (operation['status'] not in {'RUNNING', 'PUBLISHING', 'READY'}
                or operation['dataset_id'] != manifest['id']
                or composition.get('preview_sha256') != preview['preview_sha256']
                or composition.get('parents') != preview['parents'] or composition.get('episodes') != preview['episodes']
                or len(manifest['episodes']) != preview['unique_episodes']):
            raise HTTPException(409, '组合发布缺少匹配的持久冻结操作')
        if any(self._parent(db, parent['version_id']) != parent for parent in preview['parents']):
            raise HTTPException(409, '组合父版本证据已变化')
        return operation

    def _execute(self, operation_id):
        try:
            with cpu_lease(self.capacity, 'dataset_composition', operation_id, cancel=self.stop, pending=self.pending_leases) as execution_lease:
                self._execute_admitted(operation_id, execution_lease)
                status = self.operation(operation_id)['status']
                execution_lease.release('completed' if status == 'READY' else
                                        'interrupted' if self.stop.is_set() else 'failed')
        except Exception as exc:
            with self.lock, self.assets.repository.transaction() as db:
                operation = self._get(db, operation_id)
                if self.stop.is_set():
                    return
                if operation['status'] == 'QUEUED' and not self.stop.is_set():
                    self._save(db, operation, status='FAILED', error=str(exc)[:500])
                    db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',
                               ('DATASET_COMPOSITION', operation_id))
            raise

    def _execute_admitted(self, operation_id, execution_lease):
        with self.lock, self.assets.repository.transaction() as db:
            operation = self._get(db, operation_id)
            if operation['status'] not in ACTIVE:
                return
            operation = self._save(db, operation, status='RUNNING', error=None)
        directory = self.root / operation_id
        try:
            preview = operation['preview']
            request = {key: preview[key] for key in ('name', 'selections', 'parents')}
            request.update(mode='publish', preview=preview, dataset_root=str(self.generation.datasets),
                           output_root=str(self.generation.datasets), dataset_id=operation['dataset_id'],
                           operation_id=operation_id, created_at=operation['created_at'], staging=str(directory / 'episodes-staging'))
            with self.lock, self.assets.repository.lock:
                if any(self._parent(self.assets.repository.db, parent['version_id']) != parent for parent in preview['parents']):
                    raise HTTPException(409, '冻结父版本在发布前已变化')
            manifest = self._worker(request, directory, execution_lease)
            with self.lock, self.assets.repository.transaction() as db:
                execution_lease.assert_current()
                if self.stop.is_set():
                    raise RuntimeError('Dataset composition stopped before publication')
                self._save(db, operation, status='PUBLISHING')
            execution_lease.assert_current()
            binding = self.bridge.ensure_published(manifest, name=operation['name'])
            with self.lock, self.assets.repository.transaction() as db:
                execution_lease.assert_current()
                self._save(db, operation, status='READY', manifest_sha256=manifest['sha256'],
                           asset_id=binding['asset_id'], version_id=binding['version_id'], error=None)
                db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?', ('DATASET_COMPOSITION', operation_id))
        except Exception as exc:
            with self.lock:
                if execution_lease.id in self.processes:
                    raise
            # A completed directory survives metadata failures; restart retries association.
            published = (self.generation.datasets / operation['dataset_id'] / 'manifest.json').is_file()
            with self.lock, self.assets.repository.transaction() as db:
                self._save(db, operation, status='PUBLISHING' if published or self.stop.is_set() else 'FAILED',
                           error=exc.detail if isinstance(exc, HTTPException) else '组合发布中断；已发布目录将于重启恢复关联')
                if not published and not self.stop.is_set():
                    db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?', ('DATASET_COMPOSITION', operation_id))
        finally:
            # CPU inputs/results are reconstructible from the persisted frozen record.
            # A failed reap retains both the process handle and its input files.
            with self.lock:
                still_running = execution_lease.id in self.processes
            if not still_running:
                if directory.exists():
                    shutil.rmtree(directory)
                for partial in self.generation.datasets.glob('.' + operation['dataset_id'] + '.*.partial'):
                    shutil.rmtree(partial)

    def start(self):
        if self.thread is not None:
            return
        self.capacity.assert_owner()
        lease = (self.root / 'worker.lock').open('a')
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lease.close()
            raise RuntimeError('Another dataset composition dispatcher owns this data directory') from exc
        self.lease = lease
        with self.lock, self.assets.repository.transaction() as db:
            db.execute("DELETE FROM external_references WHERE owner_kind='DATASET_COMPOSITION_PREVIEW'")
            operations = [json.loads(row[0]) for row in db.execute('SELECT record FROM composition_operations')]
        self.stop.clear()
        self.queue = queue.Queue()
        for operation in operations:
            if operation['status'] in ACTIVE:
                self.queue.put(operation['id'])
        self.dispatch_pool = DispatchPool(self.queue, self._execute, self.capacity, self.stop, 'dataset-composition-cpu', business_lane='composition').start()
        self.thread = self.dispatch_pool.thread

    def close(self):
        self.stop.set()
        with self.lock:
            processes = tuple(self.processes.items())
        for lease_id, process in processes:
            reap_process(process)
            with self.lock:
                if self.processes.get(lease_id) is process and lease_id in self.pending_leases:
                    self.processes.pop(lease_id)
        if self.dispatch_pool is not None:
            self.dispatch_pool.close()
            self.dispatch_pool = self.thread = None
        with self.lock:
            if self.processes:
                raise RuntimeError("Dataset composition processes remain; worker lease is retained")
        for lease_id, lease in tuple(self.pending_leases.items()):
            lease.release('failed')
            self.pending_leases.pop(lease_id)
        with self.lock:
            if self.pending_previews:
                with self.assets.repository.transaction() as db:
                    for lease_id, owner in tuple(self.pending_previews.items()):
                        db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?', ('DATASET_COMPOSITION_PREVIEW', owner))
                        self.pending_previews.pop(lease_id)
            for lease_id, path in tuple(self.pending_scratch.items()):
                shutil.rmtree(path)
                self.pending_scratch.pop(lease_id)
        if self.lease is not None:
            self.lease.close()
            self.lease = None
