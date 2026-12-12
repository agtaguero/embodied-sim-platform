"""Legacy model rollout CPU checks and pinned file readers; no collection."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import fcntl
import sys
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
from fastapi import HTTPException
from local_platform.native.serde import atomic_json, bounded_json
from .acquisition_io import stamp
from .registry import canonical, digest
from .service import BindingUnavailable, identifier, now
from ..read_cache import ReadCache
from ..worker_resources import cpu_lease, reap_process
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess


ROOT = Path(__file__).resolve().parents[2]


class RolloutCleanupPending(RuntimeError):
    """A child still owns its allocation; do not publish or remove scratch."""


def checker_identity():
    paths = [Path(__file__).with_name(name) for name in
             ('rollouts.py', 'rollout_dataset.py', 'rollout_format.py', 'rollout_delivery.py')]
    return {'implementation_sha256': digest({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}),
            'python': platform.python_version(), 'numpy': importlib.metadata.version('numpy')}


def fd_stamp(fd):
    value=os.fstat(fd)
    return [value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns,value.st_ctime_ns]


class Reader:
    def __init__(self, stream, expected, checksum, close, changed):
        self.stream,self.expected,self.checksum=stream,expected,checksum
        self.release,self.changed=close,changed
        self.hash=hashlib.sha256(); self.closed=False; self.count=0

    def __iter__(self):
        return self

    def __next__(self):
        try:
            if fd_stamp(self.stream.fileno())!=self.expected:
                raise ValueError('Rollout changed during read')
            data=self.stream.read(1024*1024)
            if fd_stamp(self.stream.fileno())!=self.expected:
                raise ValueError('Rollout changed during read')
            if data:
                self.hash.update(data); self.count+=len(data)
                if self.count>self.expected[2] or (self.count==self.expected[2] and self.hash.hexdigest()!=self.checksum):
                    raise ValueError('Rollout stream checksum changed')
                return data
            if self.hash.hexdigest()!=self.checksum:
                raise ValueError('Rollout stream checksum changed')
        except (OSError,ValueError):
            try:
                self.changed()
            finally:
                self.close()
            raise
        self.close(); raise StopIteration

    def close(self):
        if not self.closed:
            self.closed=True
            try:
                self.stream.close()
            finally:
                self.release()


class RolloutAssets:
    def __init__(self, assets, manager):
        self.assets, self.manager = assets, manager
        self.python = sys.executable
        self.previews = ReadCache(max_entries=64, max_bytes=16 * 1024**2, weight=lambda v: len(canonical(v)), max_loaders=None)
        self.stop = threading.Event()
        self.ownership = None
        self.root = manager.directory/'model-generation'
        self.root.mkdir(parents=True,exist_ok=True)
        (self.root/'datasets').mkdir(exist_ok=True)
        self.supervision = self.root/'supervision'
        self.supervision.mkdir(exist_ok=True)
        self.active={}
        self.process_lock=threading.RLock()
        self.processes={}; self.scratch=set(); self.pending_leases={}; self.requests=0
        self.execution_lease=ContextVar('rollout_lease_'+str(id(self)),default=None)
        assets.rollouts=self

    def start(self):
        self.manager.compute_lock.assert_owner()
        if self.ownership is not None:
            raise RuntimeError('Rollout owner is already started')
        owner = (self.root/'controller.lock').open('a')
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            owner.close()
            raise RuntimeError('Another rollout owner is still using this directory')
        self.ownership = owner
        self.stop.clear()
        self.recover_scratch()

    def close(self):
        with self.process_lock:
            self.stop.set()
            processes=list(self.processes)
        for process in processes:
            reap_process(process)
            with self.process_lock:
                self.processes.pop(process,None)
        with self.process_lock:
            if self.requests or self.processes:
                raise RuntimeError('Rollout requests or readers are still active; retain resource ownership')
            for lease_id,lease in tuple(self.pending_leases.items()):
                lease.release('failed')
                self.pending_leases.pop(lease_id)
            for path in tuple(self.scratch):
                shutil.rmtree(path)
                self.scratch.discard(path)
            if self.ownership is not None:
                self.ownership.close()
                self.ownership = None

    @contextmanager
    def _request(self):
        with self.process_lock:
            if self.stop.is_set() or self.ownership is None:
                raise HTTPException(409,'旧数据读回服务正在停止或尚未启动')
            self.manager.compute_lock.assert_owner()
            self.requests+=1
        try:
            yield
        finally:
            with self.process_lock:
                self.requests-=1

    @contextmanager
    def _execution(self,scope):
        existing=self.execution_lease.get()
        if existing is not None:
            self._assert_execution(existing)
            yield existing
            return
        with cpu_lease(self.manager.compute_lock,scope,identifier('rollout'),
                       cancel=self.stop.is_set,pending=self.pending_leases) as lease:
            token=self.execution_lease.set(lease)
            try:
                yield lease
            finally:
                self.execution_lease.reset(token)

    def _assert_execution(self,lease):
        if self.stop.is_set():
            raise RuntimeError('旧数据读回服务正在停止')
        lease.assert_current()

    @contextmanager
    def _scratch(self):
        path=Path(tempfile.mkdtemp(prefix='check-',dir=self.root))
        with self.process_lock:
            self.scratch.add(path)
        try:
            yield path
        finally:
            self._remove_scratch(path)

    def _remove_scratch(self,path):
        with self.process_lock:
            if not any(path in paths for paths in self.processes.values()):
                shutil.rmtree(path)
                self.scratch.discard(path)

    def _reap(self,process):
        try:
            reap_process(process)
        except RuntimeError as exc:
            raise RolloutCleanupPending(str(exc)) from exc
        with self.process_lock:
            self.processes.pop(process,None)

    def validate(self, directory, expected, expected_files=None, *, max_seconds=135):
        with self._request(), self._execution('rollout_check') as lease:
            result = self._validate_claimed(directory, expected, expected_files, max_seconds=max_seconds, lease=lease)
            self._assert_execution(lease)
            return result

    def _validate_claimed(self, directory, expected, expected_files=None, *, max_seconds=135, lease):
        # The control process never imports numpy, reads frames or loads engines.
        deadline=time.monotonic()+min(135,max_seconds)
        if getattr(lease, 'remote', False):
            from local_platform.cluster_execution.runner import stage_tree
            before = checker_identity()
            fingerprints = self._files(directory, expected_files) if expected_files is not None else None
            inputs = stage_tree(directory, 'dataset')
            inputs['expected.json'] = canonical(expected).encode() if isinstance(canonical(expected), str) else canonical(expected)
            with lease.run('cli.rollout_check', {'arguments': [
                '--directory', {'$input': 'dataset'}, '--expected', {'$input': 'expected.json'},
                '--output', {'$output': 'result.json'}], 'result_path': {'$output': 'result.json'}},
                inputs=inputs, timeout=min(135, max_seconds)) as result:
                response = result.json('result.json', 1024**2)
                if not response.get('ok'):
                    raise ValueError(response.get('error', 'Remote rollout check failed'))
                if before != checker_identity():
                    raise ValueError('Rollout checker changed during validation')
                if fingerprints is not None and (response['result']['files'] != expected_files
                        or self._files(directory, expected_files) != fingerprints):
                    raise ValueError('Rollout files changed during validation')
                return response['result']
        with self._scratch() as tmp:
            if time.monotonic()>=deadline: raise ValueError('Rollout checking time budget exhausted')
            before=checker_identity()
            fingerprints=self._files(directory,expected_files) if expected_files is not None else None
            source=Path(tmp)/'expected.json'; output=Path(tmp)/'result.json'
            atomic_json(source,expected)
            env=lease.child_environment(allowed_environment(PYTHONPATH=str(ROOT)))
            command=[self.python,'-m','local_platform.data_assets.rollout_dataset',
                     '--directory',str(directory),'--expected',str(source),'--output',str(output)]
            with self.process_lock:
                if self.stop.is_set(): raise RuntimeError('旧数据读回服务正在停止')
                process=SupervisedProcess(command,cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    start_new_session=True,receipt_path=self.supervision/(identifier('cleanup')+'.json'),discard_receipt=True,
                    started=lambda child: self.processes.__setitem__(child, (tmp,)),
                    pass_fds=(*lease.pass_fds,self.ownership.fileno()))
                self.processes[process]=(tmp,)
            try:
                try: process.wait(timeout=max(.01,deadline-time.monotonic()))
                except subprocess.TimeoutExpired as exc: raise ValueError('Rollout CPU check timed out') from exc
                value=bounded_json(output,1024**2)
                if process.returncode or not value.get('ok'):
                    raise ValueError(value.get('error','Rollout CPU check failed'))
                if before!=checker_identity(): raise ValueError('Rollout checker changed during validation')
                if fingerprints is not None and (value['result']['files']!=expected_files or self._files(directory,expected_files)!=fingerprints):
                    raise ValueError('Rollout files changed during validation')
                return value['result']
            finally:
                self._reap(process)

    def _row(self,db,version_id):
        row=db.execute('SELECT * FROM rollout_bindings WHERE version_id=?',(version_id,)).fetchone()
        if not row: raise HTTPException(404,'模型 rollout 绑定不存在')
        return row

    def _directory(self, row):
        # Dataset IDs originate exclusively from durable server attempt IDs.
        name=row['dataset_id']
        if len(name)!=32 or any(c not in '0123456789abcdef' for c in name):
            raise ValueError('Invalid internal rollout dataset identity')
        path=self.root/'datasets'/name
        if path.is_symlink(): raise ValueError('Rollout directory is a link')
        return path

    @staticmethod
    def _files(directory, files, *, minimum=3):
        if not isinstance(files,list) or not minimum<=len(files)<=603:
            raise ValueError('Invalid rollout inventory')
        for item in files:
            if not re.fullmatch(r'rollout/(?:frame-\d{6}\.npz|transitions\.jsonl|manifest\.json)',item['path']):
                raise ValueError('Invalid rollout file path')
        return {item['path']:stamp(directory/item['path']) for item in files}

    @contextmanager
    def lease(self,version_id):
        with self._request():
            with self.assets._read() as db:
                row=self._row(db,version_id)
                if self.assets._version(db,version_id)['archived']: raise HTTPException(409,'Rollout 已归档')
                self.active[version_id]=self.active.get(version_id,0)+1
            try: yield row
            finally: self._release(version_id)

    def _release(self,version_id):
        with self.assets.repository.lock:
            self.active[version_id]-=1
            if self.active[version_id]==0: del self.active[version_id]

    def require_idle(self,version_id):
        if self.active.get(version_id): raise HTTPException(409,'Rollout 正在检查或读取，暂不能归档')

    def _state(self,row):
        report=json.loads(row['report']); state=json.loads(row['current_state'])
        try:
            current=self._files(self._directory(row),report['files'])
            if current!=json.loads(row['fingerprints']):
                state.update(availability='AVAILABLE',integrity='NOT_CHECKED',readability='NOT_CHECKED',errors=['文件状态变化，请重新检查'])
            elif state.get('checker_identity')!=checker_identity():
                state.update(readability='NOT_CHECKED',errors=['格式检查器已变化，历史检查保留，请重新检查'])
        except FileNotFoundError:
            state.update(availability='MISSING',integrity='FAILED',readability='NOT_CHECKED',errors=['Rollout 文件缺失'])
        except (ValueError,OSError):
            state.update(availability='CORRUPT',integrity='FAILED',readability='NOT_CHECKED',errors=['Rollout 文件身份无效'])
        return state

    def refresh(self,db,*,version_id=None,asset_id=None):
        clause,args=('',())
        if version_id: clause,args=(' WHERE b.version_id=?',(version_id,))
        elif asset_id: clause,args=(' WHERE v.asset_id=?',(asset_id,))
        rows=db.execute('SELECT b.* FROM rollout_bindings b JOIN versions v ON v.id=b.version_id'+clause,args).fetchall()
        for row in rows:
            db.execute('UPDATE rollout_bindings SET current_state=? WHERE version_id=?',(canonical(self._state(row)),row['version_id']))

    def require_available(self,db,version_id,visited=None):
        visited=set() if visited is None else visited
        if version_id in visited: return
        visited.add(version_id)
        self.refresh(db,version_id=version_id)
        row=db.execute('SELECT current_state FROM rollout_bindings WHERE version_id=?',(version_id,)).fetchone()
        if row:
            state=json.loads(row[0])
            if state['availability']!='AVAILABLE' or state['integrity']!='PASSED' or state['readability']!='PASSED':
                raise BindingUnavailable('rollout_bindings', version_id, '模型 rollout 当前未通过完整性和格式检查')
        for parent in self.assets._version(db,version_id)['descriptor']['process']['parent_version_ids']:
            self.require_available(db,parent,visited)

    def check(self,version_id):
        with self.lease(version_id) as row, self._execution('rollout_check') as lease:
            directory=self._directory(row); before=checker_identity(); fingerprints=None
            report=json.loads(row['report'])
            state={'availability':'AVAILABLE','integrity':'NOT_CHECKED','readability':'NOT_CHECKED',
                   'task_result':report['outcome'],'checker_identity':before,'checked_at':now(),'errors':[]}
            try:
                fingerprints=self._files(directory,report['files'])
                for item in report['files']:
                    checksum=hashlib.sha256()
                    with (directory/item['path']).open('rb') as stream:
                        remaining=item['size_bytes']
                        while remaining:
                            self._assert_execution(lease)
                            data=stream.read(min(1024*1024,remaining))
                            if not data: raise ValueError('Rollout truncated')
                            checksum.update(data); remaining-=len(data)
                        if stream.read(1) or checksum.hexdigest()!=item['sha256']:
                            raise ValueError('Rollout checksum changed')
                if self._files(directory,report['files'])!=fingerprints: raise ValueError('Rollout changed')
                state['integrity']='PASSED'
                checked=self.validate(directory,json.loads(row['expected']),report['files'])
                if checked!=report or before!=checker_identity() or self._files(directory,report['files'])!=fingerprints:
                    raise ValueError('Frozen report or check identity changed')
                state['readability']='PASSED'
            except RolloutCleanupPending:
                raise
            except (ValueError,OSError,RuntimeError,subprocess.SubprocessError):
                if state['integrity']!='PASSED':
                    state.update(availability='MISSING' if not directory.exists() else 'CORRUPT',integrity='FAILED')
                state.update(readability='FAILED',errors=['Rollout 字节、身份或格式检查失败'])
            with self.assets._transaction() as db:
                self._assert_execution(lease)
                if fingerprints and state['integrity']=='PASSED':
                    db.execute('UPDATE rollout_bindings SET fingerprints=? WHERE version_id=?',(canonical(fingerprints),version_id))
                db.execute('UPDATE rollout_bindings SET current_state=? WHERE version_id=?',(canonical(state),version_id))
                check_id=db.execute('INSERT INTO rollout_checks(version_id,report) VALUES(?,?) RETURNING id',
                                    (version_id,canonical(state))).fetchone()[0]
            return dict(state,check_id=check_id)

    def _delivery_process(self,directory,expected,report,*,frame=None,destination=None):
        with self._request(), self._execution('rollout_delivery') as lease:
            result = self._delivery_claimed(directory, expected, report, frame=frame, destination=destination, lease=lease)
            self._assert_execution(lease)
            return result

    def _delivery_claimed(self,directory,expected,report,*,frame=None,destination=None,lease):
        if getattr(lease, 'remote', False):
            before = checker_identity()
            files = report['files'] if destination is not None else [item for item in report['files']
                if item['path'] in {'rollout/manifest.json', f'rollout/frame-{frame:06d}.npz'}]
            fingerprints = self._files(directory, files, minimum=2)
            inputs = {'dataset/' + item['path']: Path(directory) / item['path'] for item in files}
            for name, value in [('expected.json', expected), ('report.json', report)]:
                encoded = canonical(value)
                inputs[name] = encoded.encode() if isinstance(encoded, str) else encoded
            arguments = ['--directory', {'$input': 'dataset'}, '--expected', {'$input': 'expected.json'},
                         '--report', {'$input': 'report.json'}, '--output', {'$output': 'result.json'}]
            if destination is None:
                handler = 'cli.rollout_check'
                arguments += ['--preview-frame', str(frame)]
            else:
                handler = 'cli.rollout_delivery'
                arguments += ['--destination', {'$output': 'delivery.zip'}]
            with lease.run(handler, {'arguments': arguments, 'result_path': {'$output': 'result.json'}},
                               inputs=inputs, timeout=135) as result:
                response = result.json('result.json', 1024**2)
                if not response.get('ok'):
                    raise ValueError(response.get('error', 'Remote rollout delivery failed'))
                if before != checker_identity() or fingerprints != self._files(directory, files, minimum=2):
                    raise ValueError('Rollout changed during delivery')
                if destination is None:
                    value = response['result']
                    if {key: value for key, value in value.items() if key != 'preview'} != report:
                        raise ValueError('Preview report differs from frozen inventory')
                    return value['preview']
                result.copy_file('delivery.zip', destination)
                return response['result']
        with self._scratch() as tmp:
            tmp=Path(tmp); output=tmp/'result.json'; source=tmp/'expected.json'
            atomic_json(source,expected)
            files = report['files'] if destination is not None else [item for item in report['files']
                if item['path'] in {'rollout/manifest.json', f'rollout/frame-{frame:06d}.npz'}]
            before=checker_identity(); fingerprints=self._files(directory,files,minimum=2)
            arguments=['--directory',str(directory),'--expected',str(source),'--output',str(output)]
            if destination is None:
                module='local_platform.data_assets.rollout_dataset'
                report_path=tmp/'report.json';atomic_json(report_path,report)
                arguments+=['--preview-frame',str(frame),'--report',str(report_path)]
            else:
                module='local_platform.data_assets.rollout_delivery'
                report_path=tmp/'report.json';atomic_json(report_path,report)
                arguments+=['--report',str(report_path),'--destination',str(destination)]
            env=lease.child_environment(allowed_environment(PYTHONPATH=str(ROOT)))
            with self.process_lock:
                if self.stop.is_set(): raise HTTPException(409,'旧数据读回服务正在停止')
                process=SupervisedProcess([self.python,'-m',module,*arguments],cwd=ROOT,env=env,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,
                    receipt_path=self.supervision/(identifier('cleanup')+'.json'),discard_receipt=True,
                    started=lambda child: self.processes.__setitem__(child,
                        (tmp,) if destination is None else (tmp, Path(destination).parent)),
                    pass_fds=(*lease.pass_fds,self.ownership.fileno()))
                self.processes[process]=(tmp,) if destination is None else (tmp,Path(destination).parent)
            try:
                process.wait(timeout=135)
                value=bounded_json(output,1024**2)
                if process.returncode or not value.get('ok'):
                    raise ValueError(value.get('error','CPU delivery failed'))
                if before!=checker_identity() or fingerprints!=self._files(directory,files,minimum=2):
                    raise ValueError('Rollout changed during delivery')
                if destination is None:
                    result=value['result']
                    if {k:v for k,v in result.items() if k!='preview'}!=report:
                        raise ValueError('Preview report differs from frozen inventory')
                    return result['preview']
                return value['result']
            finally:
                self._reap(process)

    def preview(self,version_id,frame):
        with self.lease(version_id) as row:
            report=json.loads(row['report'])
            if type(frame) is not int or not 0<=frame<report['frames']:
                raise HTTPException(422,'预览帧必须位于该回合的观测范围内')
            try:
                directory=self._directory(row)
                files=[item for item in report['files'] if item['path'] in
                       {'rollout/manifest.json', f'rollout/frame-{frame:06d}.npz'}]
                fingerprints=self._files(directory,files,minimum=2)
                key=(version_id,frame,canonical(fingerprints),canonical(checker_identity()))
                result=self.previews.get(key,lambda:self._delivery_process(
                    directory,json.loads(row['expected']),report,frame=frame))
                if fingerprints!=self._files(directory,files,minimum=2):
                    raise ValueError('Rollout changed during preview')
                return dict(result, verification_scope='SELECTED_FRAME_ONLY')
            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                raise HTTPException(409,'Rollout 预览未通过独立 CPU 检查') from exc

    def open_archive(self,version_id):
        lease=self.lease(version_id); entered=False; tmp=None
        try:
            row=lease.__enter__();entered=True
            with self.assets._admission_transaction() as db: self.require_available(db,version_id)
            report=json.loads(row['report'])
            required=sum(item['size_bytes'] for item in report['files'])+1024**2
            if shutil.disk_usage(self.root).free<required+1024**3:
                raise HTTPException(409,'完整下载临时空间不足；至少保留 1 GiB 空闲')
            tmp=Path(tempfile.mkdtemp(prefix='delivery-',dir=self.root))
            with self.process_lock:
                self.scratch.add(tmp)
            atomic_json(tmp/'owner.json',{'schema_version':'model-rollout-delivery.v1','version_id':version_id})
            destination=tmp/'dataset.zip'
            metadata=self._delivery_process(self._directory(row),json.loads(row['expected']),report,destination=destination)
            fingerprint=stamp(destination); fd=os.open(destination,os.O_RDONLY|os.O_NOFOLLOW)
            if fd_stamp(fd)!=fingerprint or fingerprint[2]!=metadata['size_bytes']:
                os.close(fd);raise ValueError('Delivery archive changed on open')
            def close():
                try:
                    self._remove_scratch(tmp)
                finally:
                    lease.__exit__(None,None,None)
            return Reader(os.fdopen(fd,'rb'),fingerprint,metadata['sha256'],close,lambda:None),dict(metadata,path='model-rollout-'+row['dataset_id']+'.zip')
        except BaseException:
            try:
                if tmp is not None: self._remove_scratch(tmp)
            finally:
                if entered: lease.__exit__(None,None,None)
            raise

    def recover_scratch(self):
        # Called only after the service owns the exclusive directory lock.
        # A retained download is always an independent, disposable derivative.
        for path in self.root.glob('delivery-*'):
            if path.is_symlink() or not path.is_dir(): continue
            try:
                owner=bounded_json(path/'owner.json',4096)
                if owner.get('schema_version')!='model-rollout-delivery.v1': continue
            except (ValueError,OSError): continue
            shutil.rmtree(path)

    def open_file(self,version_id,name):
        lease=self.lease(version_id)
        row=lease.__enter__()
        try:
            item=next((x for x in json.loads(row['report'])['files'] if x['path']==name),None)
            if not item: raise HTTPException(404,'Rollout 文件不在冻结清单中')
            path=self._directory(row)/name
            expected=json.loads(row['fingerprints'])[name]
            if stamp(path)!=expected: raise HTTPException(409,'Rollout 文件已改变，请重新检查')
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            if fd_stamp(fd)!=expected:
                os.close(fd); raise HTTPException(409,'Rollout 打开期间改变')
        except BaseException:
            lease.__exit__(None,None,None)
            raise
        def changed():
            with self.assets._transaction() as db:
                self.manager.compute_lock.assert_owner()
                row=self._row(db,version_id)
                if json.loads(row['fingerprints']).get(name)!=expected: return
                state=json.loads(row['current_state'])
                state.update(integrity='FAILED',readability='NOT_CHECKED',errors=['Rollout 读回期间发生变化'])
                db.execute('UPDATE rollout_bindings SET current_state=? WHERE version_id=?',(canonical(state),version_id))
                db.execute('INSERT INTO rollout_checks(version_id,report) VALUES(?,?)',(version_id,canonical(dict(state,checked_at=now(),check_kind='STREAM_FAILURE'))))
        return Reader(os.fdopen(fd,'rb'),expected,item['sha256'],lambda:lease.__exit__(None,None,None),changed),item
