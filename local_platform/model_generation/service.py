"""Durable, locally serial model rollout collection using the evaluation owner."""
from copy import deepcopy
from contextlib import contextmanager
import json
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid
from fastapi import HTTPException
from ..model_control import atomic_json, bounded_json, digest, now
from ..resource_evaluation.bindings import ResourceEvaluationBindings, ROOT, implementation_identity as evaluation_identity
from ..resource_evaluation.models import ResourceEvaluationRequest
from ..resource_evaluation.service import ResourceEvaluationService, TERMINAL
from .contract import implementation_identity, REQUEST_SCHEMA
from .models import ModelGenerationRequest

SOURCE = 'model_generation'
ACTIVE = {'RUNNING', 'CANCELLING'}


class Bindings(ResourceEvaluationBindings):
    def __init__(self, existing):
        self.composed, self.repo, self.leases = existing.composed, existing.repo, existing.leases

    def _verify_pin(self, kind, owner, binding):
        return super()._verify_pin(kind.replace('resource_evaluation_', 'model_generation_'), owner, binding)

    def pin_plan(self, plan):
        self._pin('model_generation_plan', plan['id'], plan['resource_binding'])

    def pin_run(self, run):
        self._pin('model_generation_run', run['id'], run['execution_binding']['resource_binding'])

    def release(self, kind, owner):
        with self.repo.transaction():
            self.repo.unpin('model_generation_'+kind, owner)


class ModelGenerationService:
    def __init__(self, manager, evaluation, assets, published):
        from ..data_assets.rollouts import RolloutAssets
        self.manager, self.store, self.evaluation = manager, manager.store, evaluation
        self.assets, self.published = assets, published
        self.bindings = Bindings(evaluation.bindings)
        self.lock, self.stop = threading.RLock(), threading.Event()
        self.thread = None
        self.ownership = None
        self.rollouts = RolloutAssets(assets, self)
        with self.store.lock, self.store.db:
            self.store.db.executescript('''
                CREATE TABLE IF NOT EXISTS model_generation_plans (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, frozen TEXT NOT NULL,
                    state TEXT NOT NULL, idempotency_key TEXT UNIQUE, request_sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS model_generation_attempts (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    run_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, UNIQUE(plan_id,ordinal));
                CREATE TABLE IF NOT EXISTS model_generation_control_commands (
                    idempotency_key TEXT PRIMARY KEY, plan_id TEXT NOT NULL REFERENCES model_generation_plans(id),
                    operation TEXT NOT NULL CHECK(operation IN ('execute','resume')), created_at TEXT NOT NULL);
            ''')

    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute('SELECT frozen,state FROM model_generation_plans WHERE id=?', (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, '模型采集计划不存在')
        plan, state = json.loads(row[0]), json.loads(row[1])
        if plan.get('plan_sha256') != digest({k:v for k,v in plan.items() if k != 'plan_sha256'}):
            raise HTTPException(409, '冻结采集计划摘要改变')
        return plan, state

    def _state(self, identifier, state):
        with self.store.lock, self.store.db:
            self.store.db.execute('UPDATE model_generation_plans SET state=? WHERE id=?', (json.dumps(state), identifier))

    def _attempts(self, identifier):
        with self.store.lock:
            return [json.loads(row[0]) for row in self.store.db.execute(
                'SELECT payload FROM model_generation_attempts WHERE plan_id=? ORDER BY ordinal', (identifier,))]

    def _attempt(self, value):
        with self.store.lock, self.store.db:
            self.store.db.execute('UPDATE model_generation_attempts SET payload=? WHERE id=?', (json.dumps(value), value['id']))

    @staticmethod
    def _public(plan):
        return {k:v for k,v in plan.items() if not k.startswith('_') and k not in {'resource_binding','execution'}}

    def get_plan(self, identifier):
        plan, state = self._load(identifier)
        attempts = self._attempts(identifier)
        for item in attempts:
            run = self.store.get(item['run_id'])
            item['run_status'] = run['status']
            item['error'] = item.get('error') or run.get('error')
        counts = {key:sum(a.get('outcome') == key for a in attempts) for key in ('SUCCESS','TASK_FAILURE','EXECUTION_ERROR')}
        return dict(self._public(plan), **state, attempts=attempts, outcomes=counts,
            published_episodes=sum(bool(a.get('asset_version_id')) for a in attempts),
            unique_source_families=len({x['source_family_id'] for x in plan['resource_binding']['instances']}),
            elapsed_seconds=self._elapsed(state))

    def list_plans(self, page=1, page_size=50, status=None, archived=None, q=''):
        clauses, values = [], []
        if status is not None:
            clauses.append("json_extract(state,'$.status')=?")
            values.append(status)
        if archived is not None:
            clauses.append("coalesce(json_extract(state,'$.archived'),0)=?")
            values.append(archived)
        if q.strip():
            # instr keeps %, _ and quotes literal; frozen names live in request.
            clauses.append("instr(lower(id || ' ' || coalesce(json_extract(frozen,'$.request.name'),'') || ' ' || "
                           "coalesce(json_extract(frozen,'$.model_id'),'')),lower(?))>0")
            values.append(q.strip())
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        # Store.lock is reentrant: keep count, selection and public details in
        # one read boundary, without decoding plans outside the requested page.
        with self.store.lock:
            total = self.store.db.execute('SELECT COUNT(*) FROM model_generation_plans' + where, values).fetchone()[0]
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            ids = [row[0] for row in self.store.db.execute(
                'SELECT id FROM model_generation_plans' + where + ' ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?',
                [*values, page_size, (page - 1) * page_size])]
            items = [self.get_plan(identifier) for identifier in ids]
        return {'items':items, 'total':total, 'page':page, 'pages':pages, 'page_size':page_size}

    def options(self):
        return dict(self.evaluation.options(), source_kind=SOURCE, local_concurrency=1,
            notice='固定 Panda 实例的真实模型 rollout；SUCCESS 与正常到达 horizon 的 TASK_FAILURE 分别发布。')

    def _build(self, request):
        request = ModelGenerationRequest.model_validate(request).model_dump(mode='json')
        base = self.evaluation._build({k:v for k,v in request.items() if k in ResourceEvaluationRequest.model_fields})
        members = []
        for index in range(request['max_candidates']):
            member = deepcopy(base['_members'][index % len(base['_members'])])
            seed = request['policy_seed']+index
            binding = member['execution_binding']
            contract = binding['frozen_contract']
            contract['policy_seed'] = seed
            contract['sha256'] = digest({k:v for k,v in contract.items() if k != 'sha256'})
            protocol = binding['policy']['protocol']
            protocol.update(seed=seed, contract_sha256=contract['sha256'])
            binding['policy']['protocol_sha256'] = digest(protocol)
            member['spec'].update(seed=seed, source_kind=SOURCE)
            members.append(member)
        base.update(source_kind=SOURCE, request=request, _members=members,
            implementation_sha256=implementation_identity(), planned_episodes=request['target_episodes'],
            candidate_policy_seeds=[m['spec']['seed'] for m in members], local_concurrency=1,
            storage_budget_scope='累计 rollout 原件与独立发布副本；每候选预留两倍 max_attempt_bytes，不因取消或恢复退还',
            conditions=base['conditions']+['总时间含排队、模型加载和执行；恢复沿用累计时间与候选预算',
            '模型策略种子按候选序号递增；固定物理快照不重新采样', '任务未成功仍可形成完整 rollout，不能当作成功示范或训练准入'])
        return base

    def preview(self, request):
        try:
            return self._public(self._build(request))
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            return {'status':'BLOCKED','reasons':[str(exc.detail)]}

    def create_plan(self, request, key=None):
        self.evaluation._key(key)
        request = ModelGenerationRequest.model_validate(request).model_dump(mode='json')
        checksum = digest(request)
        with self.lock:
            if key:
                with self.store.lock:
                    old = self.store.db.execute('SELECT id,request_sha256 FROM model_generation_plans WHERE idempotency_key=?',(key,)).fetchone()
                if old:
                    if old[1] != checksum:
                        raise HTTPException(409, '同一幂等键不能冻结不同采集计划')
                    return self.get_plan(old[0])
            plan = self._build(request)
            plan.update(id=uuid.uuid4().hex, created_at=now())
            plan['plan_sha256'] = digest(plan)
            # The established generation ledger is authoritative, including plans
            # that stop without publishing. It must never be reset on retry.
            with self.assets._transaction() as db:
                self.published.reserve_asset_split(db, [x['source_family_id'] for x in plan['resource_binding']['instances']], request['split'])
            self.bindings.pin_plan(plan)
            state = {'status':'READY','archived':False,'elapsed_before_seconds':0.,'active_since':None,
                     'reserved_storage_bytes':0,'reason':None}
            try:
                with self.store.lock, self.store.db:
                    self.store.db.execute('INSERT INTO model_generation_plans VALUES(?,?,?,?,?,?)',
                        (plan['id'],plan['created_at'],json.dumps(plan),json.dumps(state),key,checksum))
            except BaseException:
                self.bindings.release('plan',plan['id']); raise
            return self.get_plan(plan['id'])

    def _verify(self, plan, state):
        if state['archived']:
            raise HTTPException(409, '计划已归档')
        if plan['implementation_sha256'] != implementation_identity():
            raise HTTPException(409, '采集代码身份改变，请新建计划')
        self.bindings.verify(plan)
        current = self.manager.models.evaluation_binding(plan['model_id'])
        frozen = plan['_members'][0]['execution_binding']['policy']
        if any(current[k] != frozen[k] for k in ('model_id','model_manifest_sha256','weights_sha256','runtime')):
            raise HTTPException(409, '模型、权重或运行环境已改变，请新建计划')

    @staticmethod
    def _elapsed(state):
        return state['elapsed_before_seconds'] + (max(0., time.time()-state['active_since']) if state['active_since'] else 0.)

    def _halt(self, identifier, state, status, reason=None):
        state.update(elapsed_before_seconds=self._elapsed(state), active_since=None, status=status, reason=reason)
        self._state(identifier,state)

    def get_control_receipt(self, key):
        """Read a durable accepted command without checking or activating its plan."""
        self.evaluation._key(key)
        if key is None:
            return None
        with self.store.lock:
            row = self.store.db.execute(
                'SELECT idempotency_key,plan_id,operation,created_at FROM model_generation_control_commands WHERE idempotency_key=?',
                (key,)).fetchone()
        return dict(row) if row else None

    def _control_replayed(self, identifier, operation, key):
        receipt = self.get_control_receipt(key)
        if receipt and (receipt['plan_id'] != identifier or receipt['operation'] != operation):
            raise HTTPException(409, '同一幂等键不能用于不同采集计划或控制操作')
        return receipt is not None

    def _commit_control(self, identifier, operation, key, state=None):
        # Do not call _state here: its connection context would commit before
        # the receipt, allowing a lost response to activate the same command twice.
        with self.store.lock, self.store.db:
            if self._control_replayed(identifier,operation,key):
                return
            if state is not None:
                self.store.db.execute('UPDATE model_generation_plans SET state=? WHERE id=?',
                                      (json.dumps(state),identifier))
            if key is not None:
                self.store.db.execute('INSERT INTO model_generation_control_commands VALUES(?,?,?,?)',
                                      (key,identifier,operation,now()))

    def execute_plan(self, identifier, key=None):
        with self.lock:
            if self._control_replayed(identifier,'execute',key):
                return self.get_plan(identifier)
            plan,state = self._load(identifier)
            if state['status'] in ACTIVE or state['status']=='COMPLETE':
                self._commit_control(identifier,'execute',key)
                return self.get_plan(identifier)
            if state['status'] != 'READY':
                raise HTTPException(409, '已有尝试的计划请显式恢复')
            self._verify(plan,state)
            state.update(status='RUNNING', active_since=time.time())
            self._commit_control(identifier,'execute',key,state)
            return self.get_plan(identifier)

    def resume(self, identifier, key=None):
        with self.lock:
            if self._control_replayed(identifier,'resume',key):
                return self.get_plan(identifier)
            plan,state = self._load(identifier)
            if state['status'] in ACTIVE:
                raise HTTPException(409, '计划仍在执行或清理')
            self._verify(plan,state)
            if any(a['run_id'] in self.manager.executing for a in self._attempts(identifier)):
                raise HTTPException(409, '旧尝试进程尚未清理')
            state.update(status='RUNNING',active_since=time.time(),reason=None)
            self._commit_control(identifier,'resume',key,state)
            return self.get_plan(identifier)

    def cancel(self, identifier):
        with self.lock:
            _,state = self._load(identifier)
            if state['status'] in ACTIVE:
                state['status']='CANCELLING'; self._state(identifier,state)
            elif state['status']=='READY':
                self._halt(identifier,state,'CANCELLED')
            attempts = self._attempts(identifier)
        for attempt in attempts:
            if self.store.get(attempt['run_id'])['status'] not in TERMINAL:
                self.manager.cancel(attempt['run_id'])
        return self.get_plan(identifier)

    def archive(self, identifier):
        with self.lock, self.manager.proc_lock:
            _,state = self._load(identifier)
            attempts = self._attempts(identifier)
            if state['status'] in ACTIVE or any(a['run_id'] in self.manager.executing for a in attempts):
                raise HTTPException(409, '活动采集计划不能归档')
            state['archived']=True; self._state(identifier,state)
            self.bindings.release('plan',identifier)
            # Published copies have independent resource pins. Keep attempts and
            # original diagnostics until an explicit retention operation exists.
            return self.get_plan(identifier)

    def _recover_pins(self):
        # Only run under the exclusive service-directory owner lock. No other
        # instance may be between the resource commit and attempt/plan commit.
        if self.ownership is None:
            raise RuntimeError('Pin recovery requires exclusive collection ownership')
        repo=self.bindings.repo
        with repo.lock:
            owners=list(repo.db.execute("SELECT DISTINCT owner_kind,owner_id FROM resource_external_references WHERE owner_kind IN ('model_generation_plan','model_generation_run')"))
        for kind,owner in owners:
            with self.store.lock:
                if kind=='model_generation_plan':
                    row=self.store.db.execute('SELECT state FROM model_generation_plans WHERE id=?',(owner,)).fetchone()
                    orphan=not row or bool(json.loads(row[0]).get('archived'))
                else:
                    row=self.store.db.execute('SELECT 1 FROM model_generation_attempts a JOIN runs r ON r.id=a.run_id WHERE r.id=?',(owner,)).fetchone()
                    orphan=not row
            if orphan:
                self.bindings.release('plan' if kind.endswith('_plan') else 'run',owner)

    def start(self):
        ownership=(self.rollouts.root/'owner.lock').open('a')
        try: fcntl.flock(ownership,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:
            ownership.close(); raise RuntimeError('Another model collection service owns this directory')
        self.ownership=ownership
        self._recover_pins()
        self.rollouts.recover_scratch()
        # Manager.start has already marked interrupted runs failed. Recover the
        # ledger without rerunning old candidates or forgiving elapsed downtime.
        self.thread=threading.Thread(target=self._loop,daemon=True,name='model-collection-ledger'); self.thread.start()

    def close(self):
        self.stop.set()
        self.rollouts.close()
        if self.thread:
            self.thread.join(timeout=10)
        if self.thread and self.thread.is_alive():
            raise RuntimeError('Model collection controller is still stopping')
        if self.ownership:
            self.ownership.close(); self.ownership=None

    def _loop(self):
        while not self.stop.wait(.3):
            with self.store.lock:
                ids = [r[0] for r in self.store.db.execute('SELECT id FROM model_generation_plans')]
            for identifier in ids:
                if self.stop.is_set(): break
                try: self._tick(identifier)
                except Exception as exc:
                    with self.lock:
                        _,state=self._load(identifier)
                        self._halt(identifier,state,'BLOCKED',str(exc.detail if isinstance(exc,HTTPException) else exc)[-700:])

    def _tick(self, identifier):
        with self.lock:
            plan,state=self._load(identifier)
            if state['status'] not in ACTIVE: return
            attempts=self._attempts(identifier)
            pending=next((a for a in attempts if a['status']=='PENDING'),None)
            if pending:
                run=self.store.get(pending['run_id'],private=True)
                if run['status'] not in TERMINAL:
                    if state['status']=='CANCELLING' or self._elapsed(state)>=plan['request']['max_total_seconds']:
                        self.manager.cancel(run['id'])
                    return
                if run['id'] in self.manager.executing: return
            else:
                if state['status']=='CANCELLING':
                    self._halt(identifier,state,'CANCELLED'); return
                spec=plan['request']
                if sum(bool(a.get('asset_version_id')) for a in attempts)>=spec['target_episodes']:
                    self._halt(identifier,state,'COMPLETE'); return
                reason = ('候选预算耗尽' if len(attempts)>=spec['max_candidates'] else
                          '总时间预算耗尽' if self._elapsed(state)>=spec['max_total_seconds'] else
                          '累计 rollout 存储预算不足' if state['reserved_storage_bytes']+2*spec['max_attempt_bytes']>spec['max_storage_bytes'] else None)
                if reason:
                    self._halt(identifier,state,'BUDGET_EXHAUSTED',reason); return
                if shutil.disk_usage(self.manager.directory).free < spec['minimum_free_bytes']+2*spec['max_attempt_bytes']:
                    self._halt(identifier,state,'BLOCKED','可用存储空间不足'); return
                self._schedule(plan,state,len(attempts)); return
        # CPU validation and publication do not hold the cancellation lock.
        self._finish(plan,pending,run)

    def _schedule(self, plan, state, index):
        member=plan['_members'][index]
        run=self.evaluation._new_run(plan,member,plan['id'])
        run.pop('evaluation_plan_id',None); run.pop('evaluation_batch_id',None)
        run.update(model_generation_plan_id=plan['id'],model_generation_attempt_id=uuid.uuid4().hex,
                   _command_prefix=[member['execution_binding']['python'],'-u','-m','local_platform.model_generation.worker'])
        attempt={'id':run['model_generation_attempt_id'],'plan_id':plan['id'],'ordinal':index,'run_id':run['id'],
                 'status':'PENDING','policy_seed':run['seed'],'instance_version_id':run['resource_case_id'],
                 'created_at':now(),'outcome':None,'asset_version_id':None}
        state['reserved_storage_bytes']+=2*plan['request']['max_attempt_bytes']
        self.bindings.pin_run(run)
        try:
            with self.store.lock,self.store.db:
                self.store.db.execute('INSERT INTO runs VALUES(?,?,?,?)',(run['id'],'queued',run['created_at'],json.dumps(run)))
                self.store.db.execute('INSERT INTO model_generation_attempts VALUES(?,?,?,?,?)',(attempt['id'],plan['id'],index,run['id'],json.dumps(attempt)))
                self.store.db.execute('UPDATE model_generation_plans SET state=? WHERE id=?',(json.dumps(state),plan['id']))
        except BaseException:
            self.bindings.release('run',run['id']); raise
        self.store.log(run['id'],'模型采集候选已冻结并入队；本地串行执行')
        self.manager.queue.put(run['id'])

    def expected(self, plan, run):
        binding=run['execution_binding']; item=binding['resource_binding']['instances'][0]
        return dict(plan_id=plan['id'],attempt_id=run['model_generation_attempt_id'],source_family_id=item['source_family_id'],
            split=plan['request']['split'],implementation_sha256=plan['implementation_sha256'],
            model_id=plan['model_id'],model_manifest_sha256=binding['policy']['model_manifest_sha256'],
            weights_sha256=binding['policy']['weights_sha256'],instance_version_id=item['instance']['version_id'],
            snapshot_sha256=item['snapshot']['sha256'],contract_sha256=binding['frozen_contract']['sha256'],policy_seed=run['seed'])

    def remaining_seconds(self, plan_id):
        plan,state=self._load(plan_id)
        return max(0.,plan['request']['max_total_seconds']-self._elapsed(state))

    @contextmanager
    def publication_guard(self, plan, run):
        from ..data_assets.rollouts import PublicationCancelled
        with self.lock, self.manager.proc_lock:
            _,state=self._load(plan['id'])
            if (state['status']!='RUNNING' or self.store.get(run['id'])['status']!='succeeded' or self.stop.is_set()
                    or self._elapsed(state)>=plan['request']['max_total_seconds']):
                raise PublicationCancelled('采集已取消或停止，不能新发布数据资产')
            yield

    def _finish(self, plan, attempt, run):
        result=run.get('result') or {}; report=result.get('model_rollout') or {}
        attempt.update(status='DIAGNOSTIC',outcome='EXECUTION_ERROR',finished_at=now())
        if run['status']=='succeeded' and report.get('status')=='COMPLETE':
            if plan['implementation_sha256']!=implementation_identity():
                raise RuntimeError('采集检查代码改变，历史结果不能沿用当前检查')
            from ..data_assets.rollouts import PublicationCancelled
            try:
                bound=self.rollouts.publish(plan,run,self.expected(plan,run))
            except PublicationCancelled as exc:
                attempt['error']=str(exc)
                self._attempt(attempt)
                return
            except ValueError:
                if self.remaining_seconds(plan['id'])>0:
                    raise
                attempt['error']='发布检查期间总时间预算耗尽，保留诊断'
                self._attempt(attempt)
                return
            attempt.update(status='PUBLISHED',outcome=report['outcome'],asset_version_id=bound['version_id'],asset_id=bound['asset_id'],
                           steps=report['steps'],manifest_sha256=report['manifest']['sha256'])
        else:
            attempt['error']=run.get('error') or ('采集已取消，保留不完整诊断' if run['status']=='cancelled' else '采集没有完整可发布回合')
        self._attempt(attempt)

    def prepare_run(self, run_id):
        run=self.store.get(run_id,private=True)
        plan,state=self._load(run['model_generation_plan_id'])
        self._verify(plan,state)
        if state['status']!='RUNNING' or self._elapsed(state)>=plan['request']['max_total_seconds']:
            raise RuntimeError('采集已取消或总时间预算耗尽')
        self.bindings._verify_pin('model_generation_run',run_id,run['execution_binding']['resource_binding'])

    def _commit_result(self, run_id, result, failed):
        # Cancellation may arrive during native trace validation or CPU readback.
        # Its terminal state wins over a completed subprocess result.
        with self.lock, self.manager.proc_lock:
            run=self.store.get(run_id)
            _,state=self._load(run['model_generation_plan_id'])
            if run['status'] in TERMINAL:
                return False
            if state['status']!='RUNNING' or self.stop.is_set():
                self.store.update(run_id,status='cancelled',finished_at=now(),error='采集在结果提交前停止')
                return False
            getattr(self.manager,'execution_fds',lambda _id:())(run_id)
            self.store.update(run_id,status='failed' if failed else 'succeeded',finished_at=now(),progress=1,
                completed_episodes=0 if failed else 1,result=result,error='原生执行异常；仅诊断' if failed else None)
            return True

    def execute_environment(self, run_id, policy_config):
        run=self.store.get(run_id,private=True)
        if run['status']!='queued' or not policy_config: return
        plan,state=self._load(run['model_generation_plan_id']); binding=run['execution_binding']
        self.prepare_run(run_id)
        if binding['resource_evaluation_code_sha256']!=evaluation_identity():
            raise RuntimeError('排队期间原生评估代码改变')
        directory=self.manager.directory/'runs'/run_id; directory.mkdir(parents=True,exist_ok=True)
        with self.bindings.leases.prepare(binding['resource_binding'],run_id) as lease:
            generation={k:v for k,v in self.expected(plan,run).items() if k in {'plan_id','attempt_id','source_family_id','split','implementation_sha256'}}
            generation.update(schema_version=REQUEST_SCHEMA,max_storage_bytes=plan['request']['max_attempt_bytes'],minimum_free_bytes=plan['request']['minimum_free_bytes'])
            request={'schema_version':'composed-model-evaluation-request.v1','resource_binding':binding['resource_binding'],
                'resource_inputs_root':lease['directory'],'policy_config':bounded_json(policy_config,2*1024**2),
                'frozen_contract':binding['frozen_contract'],'output_dir':str(directory),'max_wall_seconds':run['max_wall_seconds'],
                'model_generation':generation}
            path=directory/'request-private.json'; atomic_json(path,request)
            env=dict(os.environ,PYTHONPATH=str(ROOT)+os.pathsep+os.environ.get('PYTHONPATH',''),PYTHONUNBUFFERED='1',OMP_NUM_THREADS='4',MKL_NUM_THREADS='4',MUJOCO_GL='egl')
            with (directory/'worker.log').open('w') as log:
                with self.manager.proc_lock:
                    if self.store.get(run_id)['status']!='queued' or self.manager.stop.is_set(): return
                    self.store.update(run_id,status='running',started_at=now())
                    process=subprocess.Popen([binding['python'],'-u','-m','local_platform.model_generation.worker','--request',str(path),'--output-dir',str(directory)],
                        cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
                        pass_fds=tuple(dict.fromkeys((*lease['pass_fds'],*getattr(self.manager,'execution_fds',lambda _id:())(run_id)))))
                    self.manager.processes[run_id]=process
                try:
                    deadline=time.monotonic()+run['max_wall_seconds']+10
                    while process.poll() is None:
                        if self.manager.stop.is_set() or self.store.get(run_id)['status'] in TERMINAL: return
                        if time.monotonic()>deadline: raise RuntimeError('采集环境超时')
                        time.sleep(.1)
                    if self.store.get(run_id)['status'] in TERMINAL: return
                    if plan['implementation_sha256']!=implementation_identity() or binding['resource_evaluation_code_sha256']!=evaluation_identity():
                        raise RuntimeError('执行期间原生或采集实现身份变化')
                    result=ResourceEvaluationService.validate_result(bounded_json(directory/'result.json',2*1024**2),run,directory)
                    failed=result.get('execution_status')!='completed'
                    if process.returncode and not failed: raise RuntimeError('采集执行器异常退出')
                    if not failed:
                        checked=self.rollouts.validate(directory,self.expected(plan,run),(result.get('model_rollout') or {}).get('files'),max_seconds=self.remaining_seconds(plan['id']))
                        if checked!=result.get('model_rollout'): raise RuntimeError('采集报告与独立读回结果不一致')
                    self._commit_result(run_id,result,failed)
                finally:
                    self.manager.terminate(process)
                    with self.manager.proc_lock: self.manager.processes.pop(run_id,None)
