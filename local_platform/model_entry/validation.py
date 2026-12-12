"""Durable admission jobs using real saved observations and the external V2 wire."""
from __future__ import annotations

from local_platform.persistence.business_queue import notify_submission
import hashlib
import json
import os
from pathlib import Path
import queue
import threading
import uuid

from fastapi import HTTPException

from local_platform.persistence.domain import connect_domain, local_statement
from local_platform.native.serde import now
from .control import ROOT, consumer_identity, external_config

TERMINAL = {'PASSED', 'FAILED', 'CANCELLED', 'INTERRUPTED'}


class ExternalValidations:
    def __init__(self, directory, registry, sessions, capacity, cleanup):
        self.directory = Path(directory) / 'external-model-validations'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.registry, self.sessions, self.capacity = registry, sessions, capacity
        self.cleanup = cleanup
        self.lock = threading.RLock()
        self.db = connect_domain(self.directory / 'jobs.sqlite3', "external_validations", rows=False)
        local_statement(self.db, 'CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE, request_sha256 TEXT NOT NULL, payload TEXT NOT NULL)')
        self.db.commit()
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.thread = None
        self.dispatch_pool = None
        self.remote_handles = {}

    def current_identity(self):
        cluster = getattr(self.capacity, 'cluster_execution', None)
        return cluster.external_models.consumer_identity() if cluster is not None else consumer_identity()

    def _save(self, value):
        with self.lock, self.db:
            self.db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(value, ensure_ascii=False), value['id']))
        return value

    def get(self, identifier):
        with self.lock:
            row = self.db.execute('SELECT payload FROM jobs WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, '模型观测动作检查不存在')
        value = json.loads(row[0])
        if value.get('cleanup_session_ids'):
            value['cleanup_pending'] = not all(self.sessions.cleanup_confirmed(x) for x in value['cleanup_session_ids'])
        return value

    def list(self, *, version_id=None, page=1, page_size=20):
        with self.lock:
            # JSON fields are inspected by SQLite so pagination does not load all reports.
            clause, args = ('WHERE json_extract(payload,\'$.version_id\')=?', [version_id]) if version_id else ('', [])
            total = self.db.execute('SELECT count(*) FROM jobs ' + clause, args).fetchone()[0]
            offset = (page - 1) * page_size
            rows = []
            if offset < total:
                rows = self.db.execute('SELECT payload FROM jobs ' + clause + ' ORDER BY rowid DESC LIMIT ? OFFSET ?',
                                       [*args, page_size, offset]).fetchall()
        return {'items': [self.get(json.loads(row[0])['id']) for row in rows], 'total': total, 'page': page, 'page_size': page_size,
                'pages': (total + page_size - 1) // page_size}

    def submit(self, version_id, deployment_id, idempotency_key=None):
        public = getattr(self.capacity, 'public_admission', False) is True
        if self.stop.is_set() or (not public and (not self.thread or not self.thread.is_alive())):
            raise HTTPException(503, '模型检查服务尚未启动或正在停止')
        if public:
            self.capacity.check_writable()
        model = self.registry.get_version(version_id)
        deployment = self.registry.get_deployment(deployment_id)
        if deployment['version_id'] != version_id or model['archived']:
            raise HTTPException(409, '模型版本已归档或部署属于其他版本')
        if 'libero-panda-osc-v1' not in model['descriptor']['targets']:
            raise HTTPException(409, '当前检查输入仅覆盖 LIBERO Panda；该模型声明的目标尚未适配')
        request = {'version_id': version_id, 'deployment_id': deployment_id,
                   'model_content_sha256': model['content_sha256'], 'deployment_content_sha256': deployment['content_sha256'],
                   'consumer_runtime_identity': self.current_identity()}
        digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        with self.lock, self.db:
            if idempotency_key:
                row = self.db.execute('SELECT request_sha256,payload FROM jobs WHERE idempotency_key=?', (idempotency_key,)).fetchone()
                if row:
                    if row[0] != digest:
                        raise HTTPException(409, '同一幂等键不能检查另一模型、部署或客户端版本')
                    return json.loads(row[1])
            value = {'id': 'ev_' + uuid.uuid4().hex, **request, 'status': 'QUEUED', 'created_at': now(),
                     'started_at': None, 'finished_at': None, 'report': None, 'error': None,
                     'scope': 'protocol_io_only', 'native_task_success_evaluated': False}
            self.db.execute('INSERT INTO jobs VALUES(?,?,?,?)', (value['id'], idempotency_key, digest, json.dumps(value)))
        notify_submission(self.queue, value['id'], self.capacity)
        return value

    def cancel(self, identifier):
        with self.lock:
            value = self.get(identifier)
            if value['status'] not in TERMINAL:
                value.update(status='CANCELLED', finished_at=now(), error='用户取消观测动作检查')
                self._save(value)
            handle = self.remote_handles.get(identifier)
        if handle is not None:
            handle.cancel()
        return value

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        with self.lock:
            from local_platform.persistence.business_queue import for_capacity
            durable = for_capacity(self.capacity)
            rows = self.db.execute('SELECT payload FROM jobs').fetchall()
            for row in rows:
                value = json.loads(row[0])
                if value['status'] not in TERMINAL:
                    state = durable.restart_state("external-validation", value["id"]) if durable else None
                    if state is not None:
                        if state in {"DISPATCHED", "ACTIVE"} and value["status"] == "RUNNING":
                            value["status"] = "QUEUED"
                            self._save(value)
                        continue
                    if value.get('cluster_attempt_id'):
                        cluster = getattr(self.capacity, 'cluster_execution', None)
                        if cluster is None:
                            raise RuntimeError('恢复托管模型检查需要原集群配置，不能假定远程已退出')
                        cluster.executor.cancel(value['cluster_attempt_id'])
                    value.update(status='INTERRUPTED', finished_at=now(), error='控制服务已重启；原检查不自动重复推理，请新建检查')
                    self._save(value)
        from local_platform.worker_resources import DispatchPool
        self.dispatch_pool = DispatchPool(self.queue, self._execute, self.capacity, self.stop, 'external-model-validation', business_lane='external-validation').start()
        self.thread = self.dispatch_pool.thread

    def close(self):
        self.stop.set()
        from local_platform.persistence.business_queue import detaching
        if detaching(self.capacity):
            if self.dispatch_pool:
                self.dispatch_pool.close(timeout=15)
            self.db.close()
            return
        for handle in tuple(self.remote_handles.values()):
            handle.cancel()
        if self.dispatch_pool:
            self.dispatch_pool.close(timeout=15)
        for identifier, handle in tuple(self.remote_handles.items()):
            if not handle.executor.wait(handle.attempt_id, timeout=30)['cleanup_complete']:
                raise RuntimeError('托管模型 Pod 尚未确认退出，保留任务账本')
            self.remote_handles.pop(identifier)
        self.db.close()

    def _execute(self, identifier):
        value = self.get(identifier)
        if value['status'] != 'QUEUED':
            return
        cluster = getattr(self.capacity, 'cluster_execution', None)
        if cluster is not None:
            return cluster.external_models.execute_validation(self, identifier)
        cancelled = lambda: self.stop.is_set() or self.get(identifier)['status'] == 'CANCELLED'
        try:
            lease = self.capacity.claim('external_model_validation', identifier, mode='cpu_shared', cancel=cancelled)
        except (RuntimeError, ValueError) as exc:
            self.capacity.assert_owner()
            with self.lock:
                current = self.get(identifier)
                if current['status'] == 'QUEUED':
                    current.update(status='FAILED', finished_at=now(), error=str(exc)[:1800])
                    self._save(current)
            return
        if lease is None:
            self.cancel(identifier)
            return
        outcome, held = 'failed', False
        try:
            lease.assert_current()
            with self.lock:
                if cancelled() or self.get(identifier)['status'] != 'QUEUED':
                    raise RuntimeError('检查已取消')
                value.update(status='RUNNING', started_at=now())
                self._save(value)
            report, checks = self._probe(value, cancelled)
            lease.assert_current()
            with self.lock:
                if cancelled():
                    raise RuntimeError('观测动作检查已取消')
                if consumer_identity() != value['consumer_runtime_identity']:
                    raise RuntimeError('检查期间客户端代码或依赖发生变化，未授予准入')
                recorded = self.registry.record_validation(value['version_id'], value['deployment_id'],
                    consumer_runtime_identity=value['consumer_runtime_identity'], passed=True, checks=checks)
                value.update(status='PASSED', finished_at=now(), report=report, validation=recorded)
                self._save(value)
                outcome = 'completed'
        except Exception as exc:
            # An attempt that lost ownership may not overwrite the recovering
            # owner's validation or terminal job record, including with failure.
            lease.assert_current()
            from ..external_policy import ExternalCleanupPending
            if isinstance(exc, ExternalCleanupPending):
                self.cleanup.hold(lease, exc.session_ids)
                held = True
                value['cleanup_pending'] = True
                value['cleanup_session_ids'] = list(exc.session_ids)
            with self.lock:
                current = self.get(identifier)
                if current['status'] in TERMINAL:
                    # Cancellation already published its outcome. Only append
                    # later cleanup evidence; preserve its timestamp/reason.
                    for key in ('cleanup_pending', 'cleanup_session_ids'):
                        if key in value:
                            current[key] = value[key]
                    self._save(current)
                else:
                    error = ('检查已取消' if cancelled() else str(exc))[:1800]
                    value.update(status='CANCELLED' if cancelled() else 'FAILED', finished_at=now(), error=error)
                    if value['status'] == 'FAILED':
                        value['validation'] = self.registry.record_validation(value['version_id'], value['deployment_id'],
                            consumer_runtime_identity=value['consumer_runtime_identity'], passed=False,
                            checks={'protocol_io': False}, error=error)
                    self._save(value)
        finally:
            if not held:
                lease.release(outcome)

    def _probe(self, job, cancelled):
        import numpy as np
        from ..external_policy import ExternalControlClient
        from ..integration import resolve_binding, verify_binding, make_evaluation_protocol
        from ..integration.schema import canonical_json
        from ..integration.wire import observation_to_tensors
        from local_platform.models.policy_client import PolicyClientV2
        from local_platform.integration.checkpoint_mapping import native_fixture_observation
        from local_platform.integration.native_profile import OBSERVATIONS
        from ..runners.libero import TASK_IDS
        model = self.registry.get_version(job['version_id'])
        deployment = self.registry.get_deployment(job['deployment_id'])
        if (model['content_sha256'] != job['model_content_sha256']
                or deployment['content_sha256'] != job['deployment_content_sha256']):
            raise RuntimeError('冻结模型或部署身份不一致')
        declared = ExternalControlClient(deployment['endpoint_url'], deployment['auth_env_var']).describe_model()
        if declared != model['descriptor']:
            raise RuntimeError('推理服务的当前模型声明与固定版本不一致')
        fixture = Path(os.environ.get('SIM_PLATFORM_MODEL_VALIDATION_FIXTURE', str(ROOT / '.local-data/vla-fixtures/libero10-task0-init0.npz')))
        if not fixture.is_file() or fixture.stat().st_size > 16 * 1024**2:
            raise RuntimeError('真实独立模型验证输入缺失或超出上限')
        meta_path = fixture.with_suffix('.json')
        if meta_path.stat().st_size > 65536:
            raise RuntimeError('验证输入元数据超出上限')
        raw = fixture.read_bytes(); meta_bytes = meta_path.read_bytes(); metadata = json.loads(meta_bytes)
        if hashlib.sha256(raw).hexdigest() != metadata.get('sha256'):
            raise RuntimeError('真实独立验证输入摘要不符')
        with np.load(fixture, allow_pickle=False) as source:
            native = {key: np.array(source[key], copy=True) for key in OBSERVATIONS}
        observation = native_fixture_observation(native, metadata['instruction'])
        task = {'id': TASK_IDS[0], 'benchmark_id': 'libero', 'suite': 'libero_10'}
        # A private probe binding permits IO testing; no READY model is persisted here.
        probe_model = dict(model, status='READY')
        integration = verify_binding(resolve_binding(probe_model, task))
        protocol = make_evaluation_protocol(probe_model, task, {'episodes': 2}, binding=integration)
        scope = {'project_id': 'local-default', 'run_id': job['id'], 'attempt_id': 'probe-1',
                 'shard_id': 'probe-0', 'policy_epoch': uuid.uuid4().hex}
        config = external_config(model, deployment, scope, integration, protocol)
        observed = []
        with self.sessions.session(config, cancel=cancelled) as ready:
            client = PolicyClientV2(**{key: ready[key] for key in ('endpoint', 'scope', 'binding', 'token', 'integration_plan')})
            stop_watch = threading.Event()
            def watch_cancel():
                while not stop_watch.wait(.1):
                    if cancelled():
                        client.channel.close()
                        return
            watcher = threading.Thread(target=watch_cancel, daemon=True)
            watcher.start()
            try:
                client.describe()
                for index, seed in enumerate((42, 43)):
                    if cancelled():
                        raise RuntimeError('检查已取消')
                    episode = f'probe-{index}'
                    context = client.open_episode('native-fixture', episode, policy_seed=seed)
                    try:
                        action = client.act_observation(context, 'native-fixture', episode, 1, observation,
                            instruction=metadata['instruction'], task_id=task['id'], recovery_timeout=300)
                        if abs(action.action['sample_period_s'] - .05) > 1e-9:
                            raise RuntimeError('服务动作周期与冻结20Hz本体合同不同')
                        observed.append({'episode': episode, 'policy_seed': seed, 'inference_seq': action.inference_seq,
                                         'request_sha256': action.payload_sha256,
                                         'physical_action_sha256': hashlib.sha256(canonical_json(action.action)).hexdigest(),
                                         'prediction_compute_ns': action.prediction_compute_ns})
                    finally:
                        if not cancelled():
                            client.close_episode(context, 'native-fixture', episode)
            finally:
                stop_watch.set(); client.channel.close(); watcher.join(timeout=1)
        report = {'report_kind': 'external_protocol_io.v1', 'fixture_sha256': metadata['sha256'],
                  'fixture_metadata_sha256': hashlib.sha256(meta_bytes).hexdigest(),
                  'wire_observation_sha256': hashlib.sha256(b''.join(v.SerializeToString(deterministic=True) for v in observation_to_tensors(observation))).hexdigest(),
                  'actual_rpc_episodes': observed, 'native_task_success_evaluated': False,
                  'weights_attestation': 'provider_declared', 'model_version': job['version_id'],
                  'session_released': True, 'synthetic_service_detection': 'not claimed; provider owns model implementation'}
        return report, {key: True for key in ('descriptor_exact', 'native_fixture_digest', 'physical_io', 'episode_reset_and_close', 'sample_period', 'owned_session_release')}
