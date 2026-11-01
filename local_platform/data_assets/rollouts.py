"""Independent model rollout publications, CPU checks and pinned file readers."""
from contextlib import contextmanager
import hashlib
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
from ..model_control import atomic_json, bounded_json
from ..model_generation.contract import implementation_identity
from ..resource_evaluation.bindings import ROOT
from .acquisition_io import stamp
from .registry import canonical, digest
from .service import identifier, now


class PublicationCancelled(RuntimeError):
    pass


def checker_identity():
    return {'implementation_sha256':implementation_identity(),'python':platform.python_version(),
            'numpy':importlib.metadata.version('numpy')}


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
            self.changed(); self.close(); raise
        self.close(); raise StopIteration

    def close(self):
        if not self.closed:
            self.closed=True; self.stream.close(); self.release()


class RolloutAssets:
    def __init__(self, assets, service):
        self.assets,self.service=assets,service
        self.root=service.manager.directory/'model-generation'
        self.root.mkdir(parents=True,exist_ok=True)
        (self.root/'datasets').mkdir(exist_ok=True)
        self.active={}; self.delivery_lock=threading.Lock(); self.check_lock=threading.Lock(); self.process_lock=threading.Lock(); self.processes=set()
        assets.rollouts=self

    def close(self):
        with self.process_lock:
            processes=list(self.processes)
        for process in processes:
            self.service.manager.terminate(process)

    def validate(self, directory, expected, expected_files=None, *, max_seconds=135):
        # The control process never imports numpy, reads frames or loads engines.
        deadline=time.monotonic()+min(135,max_seconds)
        with self.check_lock, tempfile.TemporaryDirectory(prefix='check-',dir=self.root) as tmp:
            if time.monotonic()>=deadline: raise ValueError('Rollout checking time budget exhausted')
            before=checker_identity()
            fingerprints=self._files(directory,expected_files) if expected_files is not None else None
            source=Path(tmp)/'expected.json'; output=Path(tmp)/'result.json'
            atomic_json(source,expected)
            env=dict(os.environ,PYTHONPATH=str(ROOT),CUDA_VISIBLE_DEVICES='',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
            command=[self.service.bindings.composed.python,'-m','local_platform.model_generation.dataset',
                     '--directory',str(directory),'--expected',str(source),'--output',str(output)]
            with self.process_lock:
                if self.service.stop.is_set(): raise RuntimeError('采集服务正在停止')
                process=subprocess.Popen(command,cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
                self.processes.add(process)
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
                self.service.manager.terminate(process)
                with self.process_lock: self.processes.discard(process)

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
    def _files(directory, files):
        if not isinstance(files,list) or not 3<=len(files)<=603:
            raise ValueError('Invalid rollout inventory')
        for item in files:
            if not re.fullmatch(r'rollout/(?:frame-\d{6}\.npz|transitions\.jsonl|manifest\.json)',item['path']):
                raise ValueError('Invalid rollout file path')
        return {item['path']:stamp(directory/item['path']) for item in files}

    @contextmanager
    def lease(self,version_id):
        with self.assets._transaction() as db:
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
                raise HTTPException(409,'模型 rollout 当前未通过完整性和格式检查')
        for parent in self.assets._version(db,version_id)['descriptor']['process']['parent_version_ids']:
            self.require_available(db,parent,visited)

    def publish(self,plan,run,expected):
        attempt=expected['attempt_id']
        with self.assets.repository.lock:
            old=self.assets.repository.db.execute('SELECT version_id FROM rollout_bindings WHERE dataset_id=?',(attempt,)).fetchone()
        if old:
            version=self.assets.version(old[0])
            return {'version_id':old[0],'asset_id':version['asset_id']}
        with self.service.publication_guard(plan,run):
            pass
        source=self.service.manager.directory/'runs'/run['id']
        remaining_seconds=lambda: self.service.remaining_seconds(plan['id']) if hasattr(self.service,'remaining_seconds') else 135
        report=self.validate(source,expected,run['result']['model_rollout']['files'],max_seconds=remaining_seconds())
        if report!=run['result']['model_rollout']: raise ValueError('Run report differs from verified source')
        size=sum(file['size_bytes'] for file in report['files'])
        spec=plan['request']
        if size>spec['max_attempt_bytes']: raise ValueError('Rollout publication exceeds reserved storage')
        destination=self.root/'datasets'/attempt
        staging=self.root/('publish-'+attempt)
        if staging.exists():
            if staging.is_symlink(): raise ValueError('Staging path is a link')
            shutil.rmtree(staging)  # Exact owned scratch; original attempt is retained.
        if not destination.exists():
            if shutil.disk_usage(self.root).free < spec['minimum_free_bytes']+size:
                raise ValueError('Insufficient disk space for independent publication')
            staging.mkdir(); (staging/'rollout').mkdir()
            try:
                for item in report['files']:
                    before=stamp(source/item['path'])
                    fd=os.open(source/item['path'],os.O_RDONLY|os.O_NOFOLLOW)
                    with os.fdopen(fd,'rb') as incoming, (staging/item['path']).open('xb') as outgoing:
                        if fd_stamp(incoming.fileno())!=before: raise ValueError('Source changed before copy')
                        remaining=item['size_bytes']; checksum=hashlib.sha256()
                        while remaining:
                            data=incoming.read(min(1024*1024,remaining))
                            if not data: raise ValueError('Short source file')
                            outgoing.write(data); checksum.update(data); remaining-=len(data)
                        if incoming.read(1) or fd_stamp(incoming.fileno())!=before or checksum.hexdigest()!=item['sha256']:
                            raise ValueError('Source changed during copy')
                fingerprints=self._files(staging,report['files'])
                if self.validate(staging,expected,report['files'],max_seconds=remaining_seconds())!=report or self._files(staging,report['files'])!=fingerprints:
                    raise ValueError('Published copy differs')
                staging.rename(destination)
            finally:
                if staging.exists(): shutil.rmtree(staging)
        else:
            fingerprints=self._files(destination,report['files'])
            if self.validate(destination,expected,report['files'],max_seconds=remaining_seconds())!=report or self._files(destination,report['files'])!=fingerprints:
                raise ValueError('Recovered publication differs from the attempt')
        state={'availability':'AVAILABLE','integrity':'PASSED','readability':'PASSED','task_result':report['outcome'],
               'checker_identity':checker_identity(),'checked_at':now(),'errors':[]}
        asset_id,version_id=identifier('data-asset'),identifier('data-version')
        binding=run['execution_binding']['resource_binding']
        # Pin before committing the cross-database association. A crash may leave
        # a conservative orphan pin, never an unprotected published source.
        with self.service.publication_guard(plan,run), self.assets._transaction() as db:
            self.service.bindings._pin('model_rollout_dataset',attempt,binding)
            old=db.execute('SELECT version_id FROM rollout_bindings WHERE dataset_id=?',(attempt,)).fetchone()
            if old:
                return {'version_id':old[0],'asset_id':self.assets._version(db,old[0])['asset_id']}
            self.service.published.reserve_asset_split(db,[report['source_family_id'],*['file-sha256-'+x['sha256'] for x in report['files']]],report['split'])
            descriptor={'schema_version':'data-asset-version.v1',
                'scope':{'kind':'CUSTOM','benchmark_id':'custom','task_ids':[run['task_id']],'robot_ids':['panda'],'control_modes':['joint_position']},
                'publication':{'kind':'PLATFORM_DERIVED','official_source_id':None,'publisher':'platform','source_url':None,
                    'release_revision':None,'claimed_official':False,'evidence':{'kind':'VERIFIED_MODEL_ROLLOUT','official_claim_verified':False}},
                'process':{'kind':'GENERATION','method_id':'real-model-rollout.v1','parent_version_ids':[],
                    'parameters':{'outcome':report['outcome'],'steps':report['steps'],'instruction_text':plan['request']['instruction_text'],
                                  'instruction_locale':plan['request']['instruction_locale']},'source_refs':expected},
                'usage':{'declared_purposes':[],'platform_purposes':[],'declared_split':report['split'],'platform_split':report['split']},
                'files':report['files'],'lineage':{'family_ids':[report['source_family_id']],'assurance':'VERIFIED_MODEL_ROLLOUT'}}
            db.execute('INSERT INTO assets VALUES(?,?,?,?)',(asset_id,plan['request']['name']+' · '+report['outcome'],
                '独立保存的真实模型 rollout；格式可读不等于成功示范、官方成绩或训练兼容。',now()))
            self.assets._insert_version(db,asset_id,version_id,1,descriptor)
            db.execute('INSERT INTO rollout_bindings VALUES(?,?,?,?,?,?,?)',(version_id,attempt,canonical(expected),canonical(report),canonical(fingerprints),canonical(state),now()))
            db.execute('INSERT INTO rollout_checks(version_id,report) VALUES(?,?)',(version_id,canonical(dict(state,report=report))))
        return {'version_id':version_id,'asset_id':asset_id}

    def check(self,version_id):
        with self.lease(version_id) as row:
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
            except (ValueError,OSError,RuntimeError,subprocess.SubprocessError):
                if state['integrity']!='PASSED':
                    state.update(availability='MISSING' if not directory.exists() else 'CORRUPT',integrity='FAILED')
                state.update(readability='FAILED',errors=['Rollout 字节、身份或格式检查失败'])
            with self.assets._transaction() as db:
                if fingerprints and state['integrity']=='PASSED':
                    db.execute('UPDATE rollout_bindings SET fingerprints=? WHERE version_id=?',(canonical(fingerprints),version_id))
                db.execute('UPDATE rollout_bindings SET current_state=? WHERE version_id=?',(canonical(state),version_id))
                cursor=db.execute('INSERT INTO rollout_checks(version_id,report) VALUES(?,?)',(version_id,canonical(state)))
            return dict(state,check_id=cursor.lastrowid)

    def _delivery_process(self,directory,expected,report,*,frame=None,destination=None):
        with self.check_lock, tempfile.TemporaryDirectory(prefix='check-',dir=self.root) as tmp:
            tmp=Path(tmp); output=tmp/'result.json'; source=tmp/'expected.json'
            atomic_json(source,expected)
            before=checker_identity(); fingerprints=self._files(directory,report['files'])
            arguments=['--directory',str(directory),'--expected',str(source),'--output',str(output)]
            if destination is None:
                module='local_platform.model_generation.dataset'
                arguments+=['--preview-frame',str(frame)]
            else:
                module='local_platform.data_assets.rollout_delivery'
                report_path=tmp/'report.json';atomic_json(report_path,report)
                arguments+=['--report',str(report_path),'--destination',str(destination)]
            env=dict(os.environ,PYTHONPATH=str(ROOT),CUDA_VISIBLE_DEVICES='',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
            with self.process_lock:
                if self.service.stop.is_set(): raise HTTPException(409,'采集服务正在停止')
                process=subprocess.Popen([self.service.bindings.composed.python,'-m',module,*arguments],cwd=ROOT,env=env,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
                self.processes.add(process)
            try:
                process.wait(timeout=135)
                value=bounded_json(output,1024**2)
                if process.returncode or not value.get('ok'):
                    raise ValueError(value.get('error','CPU delivery failed'))
                if before!=checker_identity() or fingerprints!=self._files(directory,report['files']):
                    raise ValueError('Rollout changed during delivery')
                if destination is None:
                    result=value['result']
                    if {k:v for k,v in result.items() if k!='preview'}!=report:
                        raise ValueError('Preview report differs from frozen inventory')
                    return result['preview']
                return value['result']
            finally:
                self.service.manager.terminate(process)
                with self.process_lock: self.processes.discard(process)

    def preview(self,version_id,frame):
        with self.lease(version_id) as row:
            with self.assets._transaction() as db: self.require_available(db,version_id)
            report=json.loads(row['report'])
            if type(frame) is not int or not 0<=frame<report['frames']:
                raise HTTPException(422,'预览帧必须位于该回合的观测范围内')
            try:
                return self._delivery_process(self._directory(row),json.loads(row['expected']),report,frame=frame)
            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                raise HTTPException(409,'Rollout 预览未通过独立 CPU 检查') from exc

    def open_archive(self,version_id):
        if not self.delivery_lock.acquire(blocking=False):
            raise HTTPException(409,'另一个完整数据集正在打包或下载，请稍后重试')
        lease=self.lease(version_id); entered=False; tmp=None
        try:
            row=lease.__enter__();entered=True
            with self.assets._transaction() as db: self.require_available(db,version_id)
            report=json.loads(row['report'])
            required=sum(item['size_bytes'] for item in report['files'])+1024**2
            if shutil.disk_usage(self.root).free<required+1024**3:
                raise HTTPException(409,'完整下载临时空间不足；至少保留 1 GiB 空闲')
            tmp=Path(tempfile.mkdtemp(prefix='delivery-',dir=self.root))
            atomic_json(tmp/'owner.json',{'schema_version':'model-rollout-delivery.v1','version_id':version_id})
            destination=tmp/'dataset.zip'
            metadata=self._delivery_process(self._directory(row),json.loads(row['expected']),report,destination=destination)
            fingerprint=stamp(destination); fd=os.open(destination,os.O_RDONLY|os.O_NOFOLLOW)
            if fd_stamp(fd)!=fingerprint or fingerprint[2]!=metadata['size_bytes']:
                os.close(fd);raise ValueError('Delivery archive changed on open')
            def close():
                try:
                    shutil.rmtree(tmp)
                finally:
                    lease.__exit__(None,None,None);self.delivery_lock.release()
            return Reader(os.fdopen(fd,'rb'),fingerprint,metadata['sha256'],close,lambda:None),dict(metadata,path='model-rollout-'+row['dataset_id']+'.zip')
        except BaseException:
            if tmp is not None: shutil.rmtree(tmp)
            if entered: lease.__exit__(None,None,None)
            self.delivery_lock.release()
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
        with self.assets._transaction() as db:
            row=self._row(db,version_id)
            self.require_available(db,version_id)
            if self.assets._version(db,version_id)['archived']: raise HTTPException(409,'Rollout 已归档')
            item=next((x for x in json.loads(row['report'])['files'] if x['path']==name),None)
            if not item: raise HTTPException(404,'Rollout 文件不在冻结清单中')
            path=self._directory(row)/name
            expected=json.loads(row['fingerprints'])[name]
            if stamp(path)!=expected: raise HTTPException(409,'Rollout 文件已改变，请重新检查')
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            if fd_stamp(fd)!=expected:
                os.close(fd); raise HTTPException(409,'Rollout 打开期间改变')
            self.active[version_id]=self.active.get(version_id,0)+1
        def changed():
            with self.assets._transaction() as db:
                row=self._row(db,version_id)
                if json.loads(row['fingerprints']).get(name)!=expected: return
                state=json.loads(row['current_state'])
                state.update(integrity='FAILED',readability='NOT_CHECKED',errors=['Rollout 读回期间发生变化'])
                db.execute('UPDATE rollout_bindings SET current_state=? WHERE version_id=?',(canonical(state),version_id))
                db.execute('INSERT INTO rollout_checks(version_id,report) VALUES(?,?)',(version_id,canonical(dict(state,checked_at=now(),check_kind='STREAM_FAILURE'))))
        return Reader(os.fdopen(fd,'rb'),expected,item['sha256'],lambda:self._release(version_id),changed),item
