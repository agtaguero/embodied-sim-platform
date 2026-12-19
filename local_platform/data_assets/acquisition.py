"""Durable fixed-release acquisition with independent raw-file and check bindings."""
from __future__ import annotations
from local_platform.persistence.business_queue import notify_submission
import fcntl
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from fastapi import HTTPException
from .acquisition_io import stamp
from .checker_identity import checker_identity
from .models import OfficialAcquisition
from .registry import canonical, digest
from .service import BindingUnavailable, identifier, now
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.worker_resources import DispatchPool, cpu_lease, reap_process
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = {'QUEUED','RUNNING','CANCELLING'}


class PinnedRead:
    def __init__(self, stream, assets, owner, version_id, fingerprint, checksum):
        self.stream, self.assets, self.owner = stream, assets, owner
        self.version_id, self.fingerprint, self.checksum = version_id, fingerprint, checksum
        self.hasher, self.count = hashlib.sha256(), 0
        self.lock = threading.Lock()

    def read(self, size):
        def unchanged():
            s = os.fstat(self.stream.fileno())
            return [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns] == self.fingerprint
        if unchanged():
            value = self.stream.read(size)
            self.hasher.update(value); self.count += len(value)
            if (unchanged() and self.count <= self.fingerprint[2] and
                    (self.count < self.fingerprint[2] and bool(value) or
                     self.count == self.fingerprint[2] and self.hasher.hexdigest() == self.checksum)):
                return value
        with self.assets._transaction() as db:
            row = db.execute('SELECT fingerprint,current_state FROM official_bindings WHERE version_id=?',
                             (self.version_id,)).fetchone()
            if row and json.loads(row['fingerprint']) == self.fingerprint:
                state = dict(json.loads(row['current_state']),availability='MISSING_OR_CHANGED',
                    integrity='FAILED',readability='NOT_CHECKED',errors=['官方原文件在流式读回期间变化'])
                db.execute('UPDATE official_bindings SET current_state=? WHERE version_id=?',
                           (canonical(state),self.version_id))
                db.execute('INSERT INTO official_checks(version_id,report) VALUES (?,?)',
                           (self.version_id,canonical(dict(state,checked_at=now(),check_kind='STREAM_FAILURE',
                            checker_identity=state.get('checker_identity') or checker_identity()))))
        raise OSError('Official file changed during streaming; response aborted')

    def close(self):
        with self.lock:
            if self.stream.closed:
                return
            self.stream.close()
            with self.assets._transaction() as db:
                db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',
                           ('OFFICIAL_FILE_READ', self.owner))


class OfficialAcquisitionService:
    def __init__(self, assets, directory, *, runtime_root=None, capacity=None):
        self.assets = assets
        self.root = Path(directory)/'official-acquisitions'
        self.root.mkdir(parents=True, exist_ok=True)
        if any(p.is_symlink() for p in (self.root,*self.root.parents)):
            raise ValueError('Acquisition storage cannot contain symlinks')
        self.runtime_root = Path(runtime_root or os.environ.get('SIM_PLATFORM_RUNTIME_ROOT',ROOT)).resolve()
        self.queue, self.stop = queue.Queue(), threading.Event()
        self.thread = self.lease = self.dispatch_pool = None
        self.capacity = capacity
        self.processes = {}
        self.pending_leases = {}
        assets.acquisitions = self

    def _get(self, db, operation_id):
        row = db.execute('SELECT record FROM acquisition_operations WHERE id=?',(operation_id,)).fetchone()
        if row is None: raise HTTPException(404,'官方获取操作不存在')
        return json.loads(row[0])

    def _save(self, db, record, **updates):
        value = dict(record, **updates, updated_at=now())
        db.execute('UPDATE acquisition_operations SET record=? WHERE id=?',(canonical(value),value['id']))
        return value

    def _pin(self, db, record):
        version = self.assets._version(db,record['version_id'])
        if version['archived'] or version['descriptor_sha256'] != record['descriptor_sha256']:
            raise HTTPException(409,'官方版本已归档或冻结描述变化')
        source_id = version['descriptor']['publication']['official_source_id']
        source = self.assets.registry.get(source_id)
        if (source is None or source['evidence'] != version['descriptor']['publication']['evidence'] or
                digest(self.assets.registry.definition(source_id)) != record['source_record_sha256']):
            raise HTTPException(409,'固定官方来源目录变化，不能继续旧操作')
        return version

    def _public(self, value):
        result = {key:item for key,item in value.items() if key not in ('source','started_at_epoch')}
        if 'result' in result:
            result['result'] = {key:item for key,item in result['result'].items() if key!='fingerprint'}
        directory = self.root/value['id']
        try:
            budget = read_json(directory/'budget.json')
            result.update(network_received_bytes=budget.get('network_received_bytes',0),
                          network_reserved_bytes=budget.get('network_reserved_bytes',0),
                          http_requests=budget.get('http_requests',0))
            progress = read_json(directory/'transport'/(value['source']['id']+'.progress.json'))
            result.update(received_bytes=progress['bytes'], requests=progress['requests'])
        except (OSError, ValueError): pass
        return result

    def operation(self, operation_id):
        with self.assets.repository.lock:
            return self._public(self._get(self.assets.repository.db,operation_id))

    def operations(self, version_id):
        with self.assets.repository.lock:
            db = self.assets.repository.db
            self.assets._version(db,version_id)
            return {'items':[self._public(json.loads(row[0])) for row in db.execute(
                'SELECT record FROM acquisition_operations WHERE version_id=? ORDER BY rowid DESC LIMIT 20',(version_id,))]}

    def _require_acquisition_target(self):
        cluster = getattr(self.capacity, "cluster_execution", None)
        if cluster is not None:
            try:
                cluster.profile_for("cli.data_acquisition", route="official_acquisition")
            except ValueError as exc:
                raise HTTPException(409, "当前集群没有可用的官方数据获取配置，请先核对任务路由和网络权限。") from exc

    def acquire(self, request, key):
        spec = OfficialAcquisition.model_validate(request).model_dump()
        if not key or not key.strip() or len(key)>128:
            raise HTTPException(422,'获取操作需要1–128字符的幂等键')
        with self.assets._transaction() as db:
            old = db.execute('SELECT id,request_sha256 FROM acquisition_operations WHERE idempotency_key=?',(key,)).fetchone()
            if old:
                if old['request_sha256'] != digest(spec): raise HTTPException(409,'幂等键已绑定其他获取请求')
                return self._public(self._get(db,old['id']))
            version = self.assets._version(db,spec['version_id'])
            if version['descriptor']['publication']['kind'] != 'OFFICIAL_RELEASE':
                raise HTTPException(409,'只有固定目录登记的官方发布版本可获取')
            previous = db.execute('SELECT id FROM acquisition_operations WHERE version_id=?',(spec['version_id'],)).fetchone()
            if previous:
                raise HTTPException(409,'此版本已有获取操作，请查询或重试原操作：'+previous[0])
            source = self.assets.registry.definition(version['descriptor']['publication']['official_source_id'])
            scratch = sum(item['size_bytes'] for item in source.get('files',{}).values()) if source['archive']=='zip' else 0
            if spec['max_storage_bytes'] < 2*source['size_bytes']+scratch:
                raise HTTPException(422,'存储预算不足以容纳原文件、传输副本及固定成员')
            self._require_acquisition_target()
            record = {'id':identifier('official-acquire'), 'version_id':spec['version_id'], 'status':'QUEUED',
                'created_at':now(), 'updated_at':now(), 'limits':{k:v for k,v in spec.items() if k!='version_id'},
                'descriptor_sha256':version['descriptor_sha256'], 'source':source,
                'source_record_sha256':digest(source), 'elapsed_seconds':0., 'attempts':0, 'error':None,
                'network_received_bytes':0,'network_reserved_bytes':0,'size_bytes':source['size_bytes']}
            self._pin(db,record)
            db.execute('INSERT INTO acquisition_operations VALUES (?,?,?,?,?)',
                (record['id'],key,digest(spec),spec['version_id'],canonical(record)))
            db.execute('INSERT INTO external_references VALUES (?,?,?)',(spec['version_id'],'OFFICIAL_ACQUISITION',record['id']))
        notify_submission(self.queue, record['id'], self.capacity)
        return self._public(record)

    def cancel(self, operation_id):
        with self.assets._transaction() as db:
            record = self._get(db,operation_id)
            if record['status'] not in ACTIVE: return self._public(record)
            status = 'CANCELLING' if record['status'] in {'RUNNING','CANCELLING'} else 'CANCELLED'
            record = self._save(db,record,status=status)
            if status=='CANCELLED':
                db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',('OFFICIAL_ACQUISITION',operation_id))
            process = self.processes.get(operation_id)
            if process is not None:
                try: process.request_stop()
                except ProcessLookupError: pass
            return self._public(record)

    def retry(self, operation_id, *, check=False):
        with self.assets._transaction() as db:
            record = self._get(db,operation_id)
            if record['status'] in ACTIVE: return self._public(record)
            if record.get('remote_checkpoint_unavailable'):
                raise HTTPException(409, '远程获取检查点尚未验证；为保留累计传输预算，须先恢复该远程任务，不能重新下载')
            if record['status']=='READY' and not check:
                return self._public(record)
            self._require_acquisition_target()
            self._pin(db,record)
            if record['elapsed_seconds'] >= record['limits']['max_seconds']:
                raise HTTPException(409,'累计时间预算已耗尽；预算及已传输字节不会在重试时重置')
            record = self._save(db,record,status='QUEUED',error=None)
            db.execute('INSERT INTO external_references VALUES (?,?,?) ON CONFLICT DO NOTHING',(record['version_id'],'OFFICIAL_ACQUISITION',operation_id))
        notify_submission(self.queue, operation_id, self.capacity)
        return self._public(record)

    def check(self, version_id):
        with self.assets.repository.lock:
            row = self.assets.repository.db.execute('SELECT id FROM acquisition_operations WHERE version_id=?',(version_id,)).fetchone()
        if row is None: raise HTTPException(409,'此版本尚未获取原文件')
        return self.retry(row[0],check=True)

    def _execute(self, operation_id):
        def cancelled():
            with self.assets.repository.lock:
                return self.stop.is_set() or self._get(self.assets.repository.db, operation_id)['status'] != 'QUEUED'
        if cancelled():
            return
        try:
            with cpu_lease(self.capacity, 'official_acquisition', operation_id, cancel=cancelled, pending=self.pending_leases) as execution_lease:
                if not cancelled():
                    self._execute_admitted(operation_id, execution_lease)
                    status = self.operation(operation_id)['status']
                    execution_lease.release({'READY': 'completed', 'CANCELLED': 'cancelled',
                                             'QUEUED': 'interrupted'}.get(status, 'failed'))
        except Exception as exc:
            with self.assets._transaction() as db:
                record = self._get(db, operation_id)
                if record['status'] == 'CANCELLED' or self.stop.is_set():
                    return
                if record['status'] == 'QUEUED' and not self.stop.is_set():
                    self._save(db, record, status='FAILED', error=str(exc)[:500])
                    db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',
                               ('OFFICIAL_ACQUISITION', operation_id))
            raise

    def _remote_worker(self, request, directory, execution_lease):
        from local_platform.cluster_execution.runner import stage_tree
        directory.mkdir(exist_ok=True)
        source_name = 'source.' + request['source']['archive']
        def owned(name):
            return (name in {source_name, 'source.copy.partial', 'budget.json', 'inspection-owner.json'}
                    or name.startswith(('transport/', 'inspection/')))
        inputs = {}
        if directory.exists():
            inputs = {name: path for name, path in stage_tree(directory, 'resume').items()
                      if owned(name.removeprefix('resume/'))}
        portable = dict(request, operation_root={'$output': '.'}, runtime_root={'$runtime': '.'}, registry_root={'$runtime': '.'})
        if inputs:
            portable['resume_root'] = {'$input': 'resume'}
        try:
            with execution_lease.run('cli.data_acquisition',
                {'request': portable, 'result_path': {'$output': 'response.json'}}, inputs=inputs,
                timeout=request['remaining_seconds'], allow_failure=True) as remote:
                # Failed/cancelled jobs may still have consumed network budget. Their
                # authenticated, fully reaped checkpoint must precede every retry.
                for row in remote.manifest['files']:
                    name = row['path']
                    if owned(name):
                        remote.copy_file(name, directory / name, overwrite=name != source_name)
                response = (remote.json('response.json', 1024**2) if any(row['path'] == 'response.json' for row in remote.manifest['files'])
                            else {'ok': False, 'error': remote.result.get('error', '远程获取未完成')})
                completion, attempt_id = remote.result, remote.attempt['attempt_id']
        except Exception:
            if execution_lease.handles:
                with self.assets._transaction() as db:
                    current = self._get(db, request['id'])
                    self._save(db, current, remote_checkpoint_unavailable=True)
            raise
        if completion.get('status') != 'succeeded' or not response.get('ok'):
            raise ValueError(response.get('error') or completion.get('error') or '远程获取已停止；已保留验证过的传输检查点')
        result = response['result']
        expected = {'sha256': request['source']['sha256'], 'size_bytes': request['source']['size_bytes']}
        from local_platform.cluster_execution.artifacts import file_identity
        if result['file_name'] != source_name or file_identity(directory / source_name) != expected:
            raise ValueError('远程原文件与冻结官方来源摘要不符')
        # Device/inode/time are local observations, never transferable evidence.
        result = dict(result, remote_fingerprint=result['fingerprint'], fingerprint=stamp(directory / source_name),
                      remote_attempt_id=attempt_id)
        return result

    def _execute_admitted(self, operation_id, execution_lease):
        directory = self.root/operation_id
        started = time.monotonic()
        process = None
        with self.assets._transaction() as db:
            record = self._get(db,operation_id)
            if record['status'] != 'QUEUED': return
            try: self._pin(db,record)
            except HTTPException as exc:
                self._save(db,record,status='FAILED',error=exc.detail)
                db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',('OFFICIAL_ACQUISITION',operation_id))
                return
            remaining = record['limits']['max_seconds']-record['elapsed_seconds']
            frozen_child = getattr(execution_lease, 'has_frozen_child', None)
            resumed = frozen_child() if frozen_child else False
            record = self._save(db,record,status='RUNNING',attempts=record['attempts']+int(not resumed),started_at_epoch=time.time())
        response_file = directory/'response.json'
        request = dict(record, operation_root=str(directory),runtime_root=str(self.runtime_root),
                       registry_root=str(self.assets.registry.root),remaining_seconds=max(.01,remaining))
        try:
            if getattr(execution_lease, 'remote', False):
                result = self._remote_worker(request, directory, execution_lease)
            else:
                if any(p.is_symlink() for p in (directory,*directory.parents)):
                    raise ValueError('获取操作存储路径包含符号链接')
                directory.mkdir(exist_ok=True)
                atomic_json(directory/'request.json',request)
                response_file.unlink(missing_ok=True)
                if remaining<=0: raise ValueError('累计时间预算已耗尽')
                environment = execution_lease.child_environment(allowed_environment(PYTHONPATH=str(ROOT), HDF5_PLUGIN_PATH=''))
                with self.assets.repository.lock:
                    current = self._get(self.assets.repository.db,operation_id)
                    if current['status']=='CANCELLING' or self.stop.is_set(): raise ValueError('获取已取消')
                    execution_lease.assert_current()
                    process = SupervisedProcess([sys.executable,'-m','local_platform.data_assets.acquisition_worker',
                        str(directory/'request.json'),str(response_file)],cwd=ROOT,env=environment,
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,
                        receipt_path=directory/(identifier('cleanup')+'.json'),
                        started=lambda child: self.processes.__setitem__(operation_id, child),
                        pass_fds=execution_lease.pass_fds)
                    self.processes[operation_id] = process
                try: process.wait(timeout=max(.01,remaining))
                except subprocess.TimeoutExpired:
                    reap_process(process)
                    raise ValueError('累计时间预算已耗尽；传输检查点保留')
                reap_process(process)
                response = read_json(response_file)
                if process.returncode or not response.get('ok'):
                    raise ValueError(response.get('error') or '获取worker中断；传输检查点保留')
                result = response['result']
            with self.assets._transaction() as db:
                execution_lease.assert_current()
                current = self._get(db,operation_id)
                self._pin(db,current)
                if current['status']=='CANCELLING' or self.stop.is_set(): raise ValueError('获取已取消')
                file_path = directory/result['file_name']
                if result['file_name'] != 'source.'+record['source']['archive'] or stamp(file_path) != result['fingerprint']:
                    raise ValueError('获取发布文件身份变化')
                if result['source_record_sha256'] != record['source_record_sha256'] or result['source_sha256'] != record['source']['sha256']:
                    raise ValueError('获取发布来源身份变化')
                report = dict(result,checked_at=now(),operation_id=operation_id)
                db.execute('INSERT INTO official_checks(version_id,report) VALUES (?,?)',(record['version_id'],canonical(report)))
                binding = db.execute('SELECT * FROM official_bindings WHERE version_id=?',(record['version_id'],)).fetchone()
                if binding is None:
                    db.execute('INSERT INTO official_bindings VALUES (?,?,?,?,?)',
                        (record['version_id'],operation_id,result['file_name'],canonical(result['fingerprint']),canonical(result)))
                else:
                    db.execute('UPDATE official_bindings SET fingerprint=?,current_state=? WHERE version_id=?',
                        (canonical(result['fingerprint']),canonical(result),record['version_id']))
                record = self._save(db,current,status='READY',error=None,result=report,
                    elapsed_seconds=current['elapsed_seconds']+time.monotonic()-started,started_at_epoch=None)
                db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',('OFFICIAL_ACQUISITION',operation_id))
        except Exception as exc:
            process = process or self.processes.get(operation_id)
            if process is not None:
                reap_process(process)
            with self.assets._transaction() as db:
                current = self._get(db,operation_id)
                status = 'CANCELLED' if current['status']=='CANCELLING' else ('QUEUED' if self.stop.is_set() else 'FAILED')
                self._save(db,current,status=status,error=str(exc)[:500],
                    elapsed_seconds=current['elapsed_seconds']+time.monotonic()-started,started_at_epoch=None)
                if status!='QUEUED':
                    db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',('OFFICIAL_ACQUISITION',operation_id))
        finally:
            process = process or self.processes.get(operation_id)
            if process is not None:
                reap_process(process)
            with self.assets.repository.lock:
                self.processes.pop(operation_id, None)

    def refresh(self, db, *, version_id=None, asset_id=None):
        current_checker = checker_identity()
        clause,args = (' WHERE b.version_id=?',(version_id,)) if version_id else ((' WHERE v.asset_id=?',(asset_id,)) if asset_id else ('',()))
        rows = db.execute('SELECT b.* FROM official_bindings b JOIN versions v ON v.id=b.version_id'+clause,args)
        for row in rows:
            state = json.loads(row['current_state'])
            try:
                if stamp(self.root/row['operation_id']/row['file_name']) != json.loads(row['fingerprint']):
                    raise ValueError('文件指纹已变化，请重新检查')
            except (OSError,ValueError):
                state.update(availability='MISSING_OR_CHANGED',integrity='NOT_CHECKED',readability='NOT_CHECKED',
                             errors=['官方原文件缺失或变化，历史检查不代表当前可用'])
                db.execute('UPDATE official_bindings SET current_state=? WHERE version_id=?',(canonical(state),row['version_id']))
                continue
            if state.get('checker_identity') != current_checker or state.get('checker_identity_stable') is not True:
                state.update(readability='NOT_CHECKED', archive_readability='NOT_CHECKED',
                    format_notice='历史格式报告缺少当前检查器身份或身份已变化；请重新核验原文件。原文件可用性和完整性单独保留。')
                db.execute('UPDATE official_bindings SET current_state=? WHERE version_id=?',(canonical(state),row['version_id']))

    def require_binding(self, db, version_id):
        self.refresh(db,version_id=version_id)
        row = db.execute('SELECT current_state FROM official_bindings WHERE version_id=?', (version_id,)).fetchone()
        if json.loads(row[0])['availability'] != 'AVAILABLE':
            raise BindingUnavailable('official_bindings', version_id, '官方原文件当前不可用，不能新增消费者或派生版本')

    def open_file(self, version_id):
        with self.assets._admission_transaction() as db:
            self.assets.require_available(db, version_id)
            version = self.assets._version(db,version_id)
            if version['archived']: raise HTTPException(409,'已归档版本不可读回')
            row = db.execute('SELECT * FROM official_bindings WHERE version_id=?',(version_id,)).fetchone()
            if row is None: raise HTTPException(409,'官方原文件尚未获取')
            path = self.root/row['operation_id']/row['file_name']
            try:
                if stamp(path)!=json.loads(row['fingerprint']): raise ValueError('Changed')
                fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
                s = os.fstat(fd)
                if [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns]!=json.loads(row['fingerprint']):
                    os.close(fd); raise ValueError('Changed')
            except (OSError,ValueError) as exc: raise HTTPException(409,'读取期间文件变化') from exc
            stream = os.fdopen(fd,'rb')
            owner = identifier('official-read')
            db.execute('INSERT INTO external_references VALUES (?,?,?)',
                       (version_id,'OFFICIAL_FILE_READ',owner))
            checksum = version['descriptor']['files'][0]['sha256']
            return PinnedRead(stream,self.assets,owner,version_id,json.loads(row['fingerprint']),checksum), row['file_name'],s.st_size,checksum

    def start(self):
        if self.thread is not None: return
        if self.capacity is None:
            raise RuntimeError('Official acquisition requires the application resource pool')
        self.capacity.assert_owner()
        lease = (self.root/'worker.lock').open('a')
        try: fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            lease.close(); raise RuntimeError('Another official acquisition worker owns this directory')
        self.lease = lease
        self.queue = queue.Queue(); self.stop.clear()
        from local_platform.persistence.business_queue import for_capacity
        durable = for_capacity(self.capacity)
        with self.assets._transaction() as db:
            db.execute("DELETE FROM external_references WHERE owner_kind='OFFICIAL_FILE_READ'")
            for row in db.execute('SELECT record FROM acquisition_operations').fetchall():
                record = json.loads(row[0])
                if record['status'] not in ACTIVE: continue
                if durable and durable.restart_state("acquisition", record["id"]) == "RECOVERY_REQUIRED":
                    continue
                charged = record['elapsed_seconds']
                if record.get('started_at_epoch'):
                    charged += max(0,time.time()-record['started_at_epoch'])
                cancelled = record['status']=='CANCELLING'
                record = self._save(db,record,status='CANCELLED' if cancelled else 'QUEUED',
                    elapsed_seconds=charged,started_at_epoch=None)
                if cancelled:
                    db.execute('DELETE FROM external_references WHERE owner_kind=? AND owner_id=?',('OFFICIAL_ACQUISITION',record['id']))
                else: self.queue.put(record['id'])
        self.dispatch_pool = DispatchPool(self.queue, self._execute, self.capacity, self.stop, 'official-source-io', business_lane='acquisition').start()
        self.thread = self.dispatch_pool.thread

    def close(self):
        self.stop.set()
        with self.assets.repository.lock:
            processes = tuple(self.processes.items())
        for operation_id, process in processes:
            reap_process(process)
            with self.assets.repository.lock:
                if (self.processes.get(operation_id) is process and
                        any(lease.run_id == operation_id for lease in self.pending_leases.values())):
                    self.processes.pop(operation_id)
        if self.dispatch_pool is not None:
            self.dispatch_pool.close()
            self.dispatch_pool = self.thread = None
        with self.assets.repository.lock:
            if self.processes:
                raise RuntimeError("Official acquisition processes remain; worker lease is retained")
        for lease_id, lease in tuple(self.pending_leases.items()):
            lease.release('failed')
            self.pending_leases.pop(lease_id)
        if self.lease:
            self.lease.close()
            self.lease = None
