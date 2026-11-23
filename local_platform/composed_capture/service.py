"""View or operate saved composed instances under the capture session lease."""
from __future__ import annotations

import hashlib
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Literal
import uuid

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from local_platform.cluster_execution.session import CAPTURE_FINISH_TIMEOUT_SECONDS
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.execution_capacity import CapacityUnavailable
from local_platform.generation.capture import TERMINAL
from local_platform.generation.capture_admission import AdmissionCaptureService
from local_platform.generation.composed_capture_cluster import SubmissionReceipt
from local_platform.native.content import canonical, file_digest, safe_path
from local_platform.native.environment import allowed_environment
from local_platform.native.serde import now
from local_platform.native.supervised_process import SupervisedProcess
from local_platform.native.worker_identity import worker_code_identity
from local_platform.resources.models import Reference
from local_platform.resources.service import reference
from .promotion import promote_candidate, recovered_demonstration
from .recording import DEFAULT_MAX_BYTES

ROOT = Path(__file__).resolve().parents[2]
WORKER = 'local_platform.composed_capture.worker'
OWNER = 'composed_capture'
COMPOSED_MODES = {'initial_state', 'keyboard_control'}


class InitialStateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instance: Reference
    mode: Literal['initial_state', 'keyboard_control'] = 'initial_state'
    max_wall_seconds: int = Field(default=300, ge=10, le=600)
    max_bytes: int = Field(default=DEFAULT_MAX_BYTES, ge=1024**2, le=DEFAULT_MAX_BYTES)


def stage_instance(tasks, request, capture_id, package, *, resume=False):
    with tasks.repo.transaction():
        instance, task, scene, snapshot = tasks._instance(request['instance'])
        tasks.repo.pin(OWNER, capture_id, instance['version_id'])
    checked = tasks._check(scene)
    if checked['status'] != 'passed':
        raise HTTPException(409, '实例的场景输入检查失败：' + str(checked['error'])[:500])
    package.mkdir(parents=True, mode=0o700, exist_ok=resume)
    inputs = list(tasks._input_files(scene))
    for item in inputs:
        target = safe_path(package, item['path'])
        target.parent.mkdir(exist_ok=True, parents=True)
        if resume and target.is_file() and target.stat().st_size == item["size_bytes"] and file_digest(target) == item["sha256"]:
            continue
        with tempfile.NamedTemporaryFile(dir=package.parent, delete=False) as dest:
            staged = Path(dest.name)
            try:
                with tasks.files.open_verified(item) as src:
                    shutil.copyfileobj(src, dest, length=1024 * 1024)
                dest.flush()
                if staged.stat().st_size != item["size_bytes"] or file_digest(staged) != item["sha256"]:
                    raise HTTPException(409, "暂存输入与固定资源版本不一致")
                staged.chmod(0o400)
                staged.replace(target)
            finally:
                staged.unlink(missing_ok=True)
    if {p.relative_to(package).as_posix() for p in package.rglob("*") if p.is_file() or p.is_symlink()} != {i["path"] for i in inputs}:
        raise HTTPException(409, "暂存目录与固定资源清单不一致")
    composition = tasks._request(scene, package, 1, {'seed': instance['data']['seed']})
    composition.pop('package_root')
    for node in composition['nodes']:
        if node['entrypoint']:
            node['entrypoint'] = str(Path(node['entrypoint']).relative_to(package))
    payload = {'composition': composition, 'task': task, 'scene': reference(scene),
               'instance': reference(instance), 'snapshot': snapshot, 'mode': request['mode'],
               'max_wall_seconds': request['max_wall_seconds'], 'max_bytes': request['max_bytes'], 'capture_id': capture_id,
               'implementation_sha256': worker_code_identity(WORKER)}
    if len(canonical(payload)) > 8 * 1024**2:
        raise HTTPException(413, '组合实例查看请求超过 8 MiB')
    return payload


class ComposedCaptureService(AdmissionCaptureService):
    def __init__(self, manager, generation, *, composed_tasks, catalog=None, recipe_catalog=None):
        super().__init__(manager, generation, catalog=catalog, recipe_catalog=recipe_catalog)
        self.composed_tasks = composed_tasks
        self.creating = threading.Condition(self.lock)
        self.initial_state_requests = 0

    def close(self):
        try:
            super().close()
        finally:
            # Staging may be reading resource files before it acquires a local or
            # remote lease. Let those requests release their pins before the
            # application closes the resource repository.
            with self.creating:
                self.creating.wait_for(lambda: self.initial_state_requests == 0)
        # A submit can fail and register its recovery handle after the first
        # shutdown pass took a snapshot of the active sessions.
        with self.lock:
            pending = [record for record in self.sessions.values() if record.get('owned')]
        for record in pending:
            self._end(record, 'interrupted', 'control_plane_shutdown')

    def _unpin(self, capture_id):
        repo = self.composed_tasks.repo
        with repo.transaction():
            repo.unpin(OWNER, capture_id)

    def _recover(self):
        if self._recovered:
            return
        self._assert_owner()
        cluster = getattr(self.manager, 'cluster_execution', None)
        for path in self.root.glob('cap-*/session.json'):
            saved = read_json(path)
            if saved.get('mode') not in COMPOSED_MODES or saved['status'] in TERMINAL:
                continue
            if saved.get('cluster_submission'):
                SubmissionReceipt(cluster, saved['id'], saved.get('cluster_attempt_id')).release('interrupted')
            recovered = recovered_demonstration(self.generation, saved)
            if recovered:
                atomic_json(path, dict(saved, **recovered))
            elif saved.get('cluster_submission'):
                atomic_json(path, dict(saved, status='interrupted', reason='control_plane_restarted', ended_at=now()))
        super()._recover()
        # Entries can outlive shutdown between native reclamation and unpin.
        repo = self.composed_tasks.repo
        with repo.transaction():
            repo.db.execute('DELETE FROM resource_external_references WHERE owner_kind=?', (OWNER,))

    def _end(self, record, status, reason, *, preserve_output=False):
        super()._end(record, status, reason, preserve_output=preserve_output)
        if record['summary'].get('mode') in COMPOSED_MODES:
            self._unpin(record['summary']['id'])

    def command(self, capture_id, token, operation, packet=None):
        if operation in {'step', 'finish'}:
            with self.lock:
                record = self._record(capture_id, token)
                mode = record['summary'].get('mode')
                if mode == 'initial_state':
                    raise HTTPException(409, '此会话仅查看保存的初态，可续租或取消')
                if mode == 'keyboard_control' and operation == 'step':
                    if not isinstance(packet, dict) or packet.get('protocol', 'local-capture-input.v1') != 'local-capture-input.v1':
                        raise HTTPException(422, '自建推块键鼠控制需要 v1 世界系平移输入')
        return super().command(capture_id, token, operation, packet)

    def _receive(self, record, timeout=10, *, preserve_output=False):
        finish = preserve_output and record['summary'].get('mode') == 'keyboard_control'
        # Same budget as the Pod session. At the 160 MiB request cap, a synthetic
        # compressed write, two hashed readbacks and the seal copy took 9.4 s on a
        # 4-core host (2026-11-22); settle windows render before that.
        result = super()._receive(record, CAPTURE_FINISH_TIMEOUT_SECONDS if finish else timeout,
                                  preserve_output=preserve_output)
        if finish:
            quality = result['quality']
            if (quality.get('accepted') is True) != bool(result.get('episode_path')):
                raise ValueError('Candidate receipt and quality decision disagree')
            with self._end_guard(record):
                self._assert_current(record)
                record['view'] = {k: result[k] for k in record['view'] if k in result}
                record['summary']['steps'] = quality['steps']
                if result.get('episode_path'):
                    record['manifest_sha256'] = result['manifest_sha256']
                    record['recording_sha256'] = result['recording_sha256']
        return result

    def _fetch_remote_output(self, record, verified):
        if record['summary'].get('mode') != 'keyboard_control':
            return super()._fetch_remote_output(record, verified)
        # The immutable scene files already occupy output/files. Import only
        # the Pod's authenticated episode and its separately sealed dataset.
        output = record['directory'] / 'output'
        with tempfile.TemporaryDirectory(dir=record['directory']) as temporary:
            stage = Path(temporary)
            for name in ('episodes', 'sealed'):
                verified.copy_tree('capture/' + name, stage / name)
            with self._end_guard(record):
                self._assert_current(record)
                verified.assert_current()
                for name in ('episodes', 'sealed'):
                    if (output / name).exists():
                        verified.verify_tree("capture/" + name, output / name)
                    else:
                        (stage / name).rename(output / name)
                record['sealed_attempt'] = verified

    def _publish(self, record, path):
        if record['summary'].get('mode') != 'keyboard_control':
            return super()._publish(record, path)
        return promote_candidate(self, record, path)

    def create_initial_state(self, request):
        with self.creating:
            if self.stop.is_set():
                raise HTTPException(409, '采集服务正在停止')
            self.initial_state_requests += 1
        try:
            return self._create_initial_state(request)
        finally:
            with self.creating:
                self.initial_state_requests -= 1
                self.creating.notify_all()

    def _create_initial_state(self, request, *, identity=None):
        request = InitialStateRequest.model_validate(request).model_dump(mode='json')
        if request['instance']['kind'] != 'instance':
            raise HTTPException(422, '请选择已保存的组合任务实例版本')
        capture_id, token = identity or ('cap-' + uuid.uuid4().hex, secrets.token_urlsafe(32))
        directory = self.root / capture_id
        summary = {'id': capture_id, 'created_at': now(), 'status': 'starting', 'request': request,
                   'mode': request['mode'], 'steps': 0, 'token_sha256': hashlib.sha256(token.encode()).hexdigest()}
        with self.lock:
            self._recover()
            if self.stop.is_set():
                raise HTTPException(409, '采集服务正在停止')
            directory.mkdir(mode=0o700, exist_ok=identity is not None)
            atomic_json(directory / 'session.json', summary)
        record = None
        package = directory / 'output' / 'files'
        try:
            payload = stage_instance(self.composed_tasks, request, capture_id, package, resume=identity is not None)
            atomic_json(directory / 'output' / 'spec.json', payload)
            cluster = getattr(self.manager, 'cluster_execution', None)
            remote = None
            if self.stop.is_set():
                raise HTTPException(409, '采集服务正在停止')
            if cluster:
                from local_platform.generation.composed_capture_cluster import begin
                # Commit the lookup key before the executor can create a Job.
                summary['cluster_submission'] = True
                atomic_json(directory / 'session.json', summary)
                remote, lease = begin(cluster, capture_id, payload, package)
                summary.update(cluster_attempt_id=lease.id)
            with self.lock:
                if remote is None:
                    if self.stop.is_set():
                        raise HTTPException(409, '采集服务正在停止')
                    try:
                        lease = self.manager.compute_lock.claim('capture', capture_id, mode='gpu', timeout=0, workload='execution')
                    except CapacityUnavailable as exc:
                        raise HTTPException(409, str(exc)) from exc
                    if lease is None:
                        raise HTTPException(409, '当前没有可用 GPU 采集资源')
                started = time.monotonic()
                record = {'owned': True, 'execution_lease': lease, 'remote_capture': remote,
                          'process': None, 'directory': directory, 'responses': queue.Queue(maxsize=4),
                          'last_contact': started, 'started': started, 'view': {}, 'summary': summary,
                          'startup_deadline': started + min(90, request['max_wall_seconds'])}
                self.sessions[capture_id] = record
                summary['capture_code_sha256'] = payload['implementation_sha256']
                summary['execution_capacity'] = {'mode': 'gpu', 'cpu_slots': lease.cpu_slots, 'lease_id': lease.id,
                    'backend': 'kubernetes' if remote else 'local'}
                atomic_json(directory / 'session.json', summary)
                if self.stop.is_set():
                    raise HTTPException(409, '采集服务正在停止')
                if not remote:
                    record['process'] = self._spawn_initial_state(record, package)
                    threading.Thread(target=self._read_responses, args=(record,), daemon=True).start()
            timeout = min(90, request['max_wall_seconds'])
            if remote:
                record['responses'].put(remote.ready(timeout))
            view = self._receive(record, timeout)
            with self._end_guard(record):
                self._assert_current(record)
                source = view.get('source', {})
                snapshot = payload['snapshot']
                if (view.get('mode') != request['mode'] or view.get('steps') != 0 or view.get('physics_steps') != 0
                        or view.get('sequence') != 0
                        or not view.get('frame_jpeg') or view.get('state') != snapshot['baseline_observation']
                        or source.get('instance') != request['instance'] or source.get('snapshot_sha256') != snapshot['sha256']
                        or source.get('model_identity_sha256') != snapshot['model_identity_sha256']
                        or source.get('runtime_identity_sha256') != snapshot['runtime_identity_sha256']):
                    raise HTTPException(409, '原生首帧与保存的实例不匹配')
                record['view'] = view
                record['last_contact'] = time.monotonic()
                summary.update(status='running', source=source)
                summary['execution_capacity']['gpu_uuid'] = lease.gpu_uuid
                atomic_json(directory / 'session.json', summary)
                return {**self._public(record), 'token': token}
        except BaseException:
            if record is None and summary.get('cluster_submission'):
                # The caller may have lost the reply after the executor committed
                # its receipt. Keep the pin and give the watchdog the same
                # reclaimable record it uses for failed running sessions.
                record = {'owned': True, 'execution_lease': SubmissionReceipt(cluster, capture_id),
                          'directory': directory, 'summary': summary, 'view': {},
                          'ending': ('failed', 'native_initialization_failed', False)}
                with self.lock:
                    self.sessions[capture_id] = record
            if record is not None:
                self._end(record, 'failed', 'native_initialization_failed')
            else:
                self._unpin(capture_id)
                shutil.rmtree(directory / 'output', ignore_errors=True)
                atomic_json(directory / 'session.json', dict(summary, status='failed', reason='instance_preflight_failed', ended_at=now()))
            raise

    def _spawn_initial_state(self, record, package):
        lease = record['execution_lease']
        environment = lease.child_environment(allowed_environment(
            MUJOCO_GL='egl', PYOPENGL_PLATFORM='egl', PYTHONPATH=str(ROOT)))
        directory = record['directory']
        return SupervisedProcess(
            [self.composed_tasks.python, '-u', '-m', WORKER,
             '--spec', str(directory / 'output' / 'spec.json'), '--package', str(package),
             '--output-dir', str(directory / 'output')],
            cwd=directory, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True,
            receipt_path=directory / 'process-cleanup.json', pass_fds=lease.pass_fds,
            started=lambda child: record.__setitem__('process', child))


def mount_initial_state_api(app, service):
    @app.post('/api/capture-sessions/composed-initial-state', status_code=201)
    def create_initial_state(request: InitialStateRequest, idempotency_key: str | None = Header(default=None)):
        options = {"key": idempotency_key} if getattr(service, "durable_commands", False) is True else {}
        return service.create_initial_state(request.model_dump(mode='json'), **options)
