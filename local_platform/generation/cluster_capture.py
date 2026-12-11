"""Controller-side interactive capture over a fenced remote Pod session."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
from copy import deepcopy
import ipaddress
import queue
import secrets
import shutil
import time
import uuid

import httpx
from fastapi import HTTPException

from local_platform.data_assets.dataset import atomic_json
from local_platform.native.content import canonical
from local_platform.native.serde import now
from local_platform.persistence.business_queue import ControllerDetached, for_capacity
from local_platform.cluster_execution.models import AttemptFenced, ClusterExecutionError
from local_platform.cluster_execution.recipe_freeze import recipe_freeze
from local_platform.cluster_execution.runner import RemoteWorkerRunner
from local_platform.cluster_execution.session import (CAPTURE_FINISH_TIMEOUT_SECONDS, COMMAND_PROTOCOL,
    CaptureResponseUnknown, command_token, issued_capture_command)


class CaptureAllocation:
    """Retain the remote reservation until Kubernetes proves termination."""
    def __init__(self, handle, mode):
        self.handle, self.mode = handle, mode
        self.id, self.fencing_token = handle.attempt_id, handle.fencing_token
        self.cpu_slots = handle.attempt['envelope']['requirements']['cpu_slots']

    @property
    def gpu_uuid(self):
        devices = (self.handle.attempt.get('bootstrap') or {}).get('gpu_devices', [])
        return devices[0]['uuid'] if devices else None

    def assert_current(self):
        return self.handle.assert_current()

    def release(self, outcome='completed'):
        attempt = self.handle.attempt
        if not attempt['cleanup_complete']:
            if attempt['state'] != 'succeeded':
                self.handle.cancel()
            attempt = self.handle.executor.wait(self.id, timeout=30)
        if not attempt['cleanup_complete']:
            raise ClusterExecutionError('Capture Pod reclamation remains unconfirmed')
        self.handle.cleanup_inputs()


class CaptureTransport:
    def __init__(self, handle):
        self.handle, self.sequence = handle, 0
        self.session = None
        self.failed = False

    def ready(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.handle.assert_current()
            attempt = self.handle.attempt
            session = (attempt.get('progress') or {}).get('session')
            if session:
                if (session.get('id') != self.handle.attempt_id or session.get('sequence') != 0
                        or session.get('path') != '/commands'
                        or type(session.get('port')) is not int or not 1 <= session['port'] <= 65535
                        or not isinstance(session.get('initial'), dict)):
                    raise AttemptFenced('Capture readiness differs from its authenticated session')
                self.session = session
                return session['initial']
            if attempt['cleanup_complete']:
                raise ClusterExecutionError('Capture terminated before readiness')
            time.sleep(.1)
        raise TimeoutError('Capture Pod did not become ready before its startup deadline')

    def _endpoint(self, *, recovering_finish=False):
        attempt = self.handle.attempt
        pods = self.handle.executor._owned_pods(attempt)
        pod = next((value for value in pods if value['metadata']['uid'] == attempt['pod_uid']), None)
        if pod is None:
            raise AttemptFenced('Capture Pod is not the current running worker')
        self.handle.executor._validate_pod_spec(attempt, pod)
        phase = pod.get('status', {}).get('phase')
        if recovering_finish and phase == "Succeeded":
            return None
        if phase != "Running":
            raise AttemptFenced('Capture Pod is not the current running worker')
        address = ipaddress.ip_address(pod['status']['podIP'])
        host = '[' + str(address) + ']' if address.version == 6 else str(address)
        return f'http://{host}:{self.session["port"]}/commands'

    def command(self, operation, packet=None):
        self.handle.assert_current()
        if self.session is None or self.failed:
            raise RuntimeError('Capture session has not become ready')
        issued = issued_capture_command.get()
        reproducible = self.session.get('protocol') == COMMAND_PROTOCOL
        if issued and issued["replayed"] and not reproducible:
            raise AttemptFenced("Capture worker cannot prove the outcome of the previous delivery")
        sequence = issued["sequence"] if issued else self.sequence + 1
        payload = {'session_id': self.handle.attempt_id, 'sequence': sequence, 'operation': operation}
        if reproducible:
            payload.update(command_id=issued["id"] if issued else str(uuid.uuid4()), expected_revision=sequence-1)
        else:
            self.sequence = sequence
        if operation == 'step':
            payload['input'] = packet
        token = self.handle.executor.store.worker_token(self.handle.attempt_id)
        if reproducible:
            token = command_token(token, self.handle.attempt_id)
        try:
            recovering_finish = bool(reproducible and issued and issued.get("recovering_finish"))
            endpoint = None if reproducible and self.handle.attempt["cleanup_complete"] else self._endpoint(
                recovering_finish=recovering_finish)
            if endpoint is None:
                try:
                    with self.handle.wait(timeout=3) as verified:
                        completed = verified.json("capture-command-result.json")
                except TimeoutError as exc:
                    if recovering_finish:
                        raise CaptureResponseUnknown("Awaiting the original worker's sealed finish receipt") from exc
                    raise
                result = completed.get("reply",{})
                if (completed.get("request") != payload or result.get("session_id") != self.handle.attempt_id
                        or result.get("command_id") != payload["command_id"] or result.get("sequence") != sequence
                        or not isinstance(result.get("response"),dict)):
                    raise AttemptFenced("Sealed capture command differs from the outstanding request")
                self.sequence = sequence
                return result["response"]
            timeout = CAPTURE_FINISH_TIMEOUT_SECONDS + 5 if operation == 'finish' else 35
            with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                response = client.post(endpoint, json=payload, headers={'Authorization': 'Bearer ' + token})
            if len(response.content) > 4 * 1024**2:
                raise ValueError('Capture response exceeds its transport budget')
            response.raise_for_status()
            result = response.json()
            if (result.get('session_id') != self.handle.attempt_id or result.get('sequence') != sequence
                    or reproducible and result.get('command_id') != payload['command_id']
                    or not isinstance(result.get('response'), dict)):
                raise AttemptFenced('Capture response belongs to a different command')
            self.sequence = sequence
            return result['response']
        except (CaptureResponseUnknown, ControllerDetached):
            raise
        except httpx.TransportError as exc:
            if reproducible and issued:
                raise CaptureResponseUnknown("Capture command delivery is awaiting its original receipt") from exc
            self.failed = True
            self.handle.cancel()
            raise
        except BaseException:
            self.failed = True
            if not self.handle.attempt["cleanup_complete"]:
                self.handle.cancel()
            raise

    def poll(self):
        attempt = self.handle.attempt
        return 0 if attempt['cleanup_complete'] else None


def capture_route(recipe_id):
    """Select a profile from declarations; admission is checked in that image."""
    from .capture_admission import _local_declarations
    for row in _local_declarations():
        if row['id'] == recipe_id:
            return 'capture.' + row['capture_backend']
    raise HTTPException(422, '该任务没有固定的云端录制运行时路由')


def catalog(service):
    """Display target-image options. Session admission requires its own verified freeze."""
    from .capture_admission import _local_declarations
    declarations = _local_declarations()
    cluster = service.manager.cluster_execution
    profiles = cluster.executor.configuration.profiles
    key = canonical({'profiles': {name: profile.sha256 for name, profile in profiles.items()},
                     'routes': cluster.executor.configuration.routes, 'ids': [row['id'] for row in declarations]})
    with service.catalog_lock:
        cached = service.cluster_catalog_cache
        if cached and cached['key'] == key and time.monotonic() - cached['time'] < 60:
            return deepcopy(cached['value'])
        groups = {}
        for row in declarations:
            groups.setdefault('capture.' + row['capture_backend'], []).append(row)
        items, checks = [], []
        for route, declared in groups.items():
            try:
                profile = cluster.profile_for('capture', route=route)
                invocation = {'recipe_ids': [row['id'] for row in declared]}
                probes = getattr(cluster, 'display_probes', None)
                if probes is None:
                    with RemoteWorkerRunner(cluster).run('capture_catalog', 'catalog-' + uuid.uuid4().hex,
                            'capture.catalog', invocation, route=route, cancelled=service.stop.is_set) as verified:
                        result = verified.result
                        verified.handle.cleanup_inputs()
                else:
                    status, result = probes.observe('capture_catalog', 'capture.catalog', invocation, route=route,
                                                    start=True, max_age=60)
                    checks.append(dict(status, route=route))
                    if result is None:
                        items.extend({**row, 'available': False, 'dependencies_available': False, 'preflight_required': False,
                                      'reason': status.get('error') or '正在核对目标镜像的采集能力',
                                      'validation_status': 'pending' if status['refreshing'] else 'unavailable'}
                                     for row in declared)
                        continue
                if (result.get('cluster') != {'image_digest': profile.image, 'profile_sha256': profile.sha256}
                        or {row['id'] for row in result['items']} != {row['id'] for row in declared}):
                    raise ValueError('目标镜像的录制声明或 profile 身份不一致')
                items.extend(result['items'])
            except (ValueError, RuntimeError, HTTPException) as exc:
                reason = str(getattr(exc, 'detail', exc))[:300]
                items.extend({**row, 'available': False, 'dependencies_available': False, 'preflight_required': False,
                              'reason': '目标镜像录制目录不可用：' + reason,
                              'validation_status': 'unavailable'} for row in declared)
        value = {'items': items, 'verification_scope': 'DISPLAY_SNAPSHOT', 'execution_backend': 'kubernetes', 'checks': checks}
        if not any(check['refreshing'] for check in checks):
            service.cluster_catalog_cache = {'key': key, 'time': time.monotonic(), 'value': deepcopy(value)}
        return value


def create(service, request, *, identity=None):
    cluster = service.manager.cluster_execution
    runner = RemoteWorkerRunner(cluster)
    capture_id, token = identity or ('cap-' + uuid.uuid4().hex, secrets.token_urlsafe(32))
    route = capture_route(request['recipe_id'])
    recipe_id = request['recipe_id']
    profile = cluster.profile_for('capture', route=route)
    if cluster.profile_for('capture.freeze', route=route).sha256 != profile.sha256:
        raise HTTPException(409, '采集校验和运行必须使用相同的资源配置')
    durable = for_capacity(getattr(service.manager, 'compute_lock', None))
    with recipe_freeze(runner, durable.store if durable else None, 'capture', capture_id, recipe_id, route,
                       profile, service.stop.is_set) as inspection:
        frozen = inspection.result
        if (frozen['recipe']['id'] != recipe_id or frozen['cluster']['profile_sha256'] != profile.sha256
                or frozen['cluster']['image_digest'] != profile.image):
            raise HTTPException(409, '采集预检必须使用实际录制的目标镜像与资源 profile')
        recipe = frozen['recipe']
        if not recipe.get('available'):
            raise HTTPException(409, recipe.get('reason') or '目标镜像的采集任务尚未通过原生验收')
        spec = {'schema': 'cluster-capture-spec.v1', 'id': capture_id, 'recipe': recipe,
                'request': request, 'capture_code_sha256': frozen['capture_code_sha256'],
                'worker_code_sha256': frozen['worker_code_sha256'], 'execution': recipe['execution'],
                'cluster': {**frozen['cluster'], 'route': route, 'preflight_attempt_id': inspection.attempt['attempt_id'],
                            'preflight_result_sha256': inspection.attempt['result_sha256']}}
    directory = service.root / capture_id
    with service.lock:
        service._recover()
        if service.stop.is_set():
            raise HTTPException(409, '采集服务正在停止')
        directory.mkdir(exist_ok=identity is not None)
        atomic_json(directory / 'spec.json', spec)
        handle = runner.begin('capture', capture_id, 'capture', {'spec_file': {'$input': 'capture.json'}},
                              inputs={'capture.json': canonical(spec)}, route=route)
        lease = CaptureAllocation(handle, recipe['resource_mode'])
        record = {'owned': True, 'execution_lease': lease, 'remote_capture': CaptureTransport(handle),
                  'process': None, 'directory': directory, 'last_contact': time.monotonic(),
                  'responses': queue.Queue(maxsize=4),
                  'startup_deadline': time.monotonic() + min(90, request['max_wall_seconds']),
                  'started': time.monotonic(), 'view': {}, 'spec': spec,
                  'summary': {'id': capture_id, 'created_at': now(), 'status': 'starting', 'request': request,
                              'token_sha256': hashlib.sha256(token.encode()).hexdigest(), 'steps': 0,
                              'capture_code_sha256': spec['capture_code_sha256'],
                              'cluster_attempt_id': handle.attempt_id,
                              'execution_capacity': {'backend': 'kubernetes', 'mode': lease.mode,
                                  'cpu_slots': lease.cpu_slots, 'lease_id': lease.id,
                                  'fencing_token': lease.fencing_token}}}
        service.sessions[capture_id] = record
        atomic_json(directory / 'session.json', record['summary'])
    try:
        initial = record['remote_capture'].ready(min(90, request['max_wall_seconds']))
        if initial.get('ok') is not True:
            raise RuntimeError('Remote native capture initialization failed')
        with service.lock:
            service._assert_current(record)
            record['view'] = {key: value for key, value in initial.items() if key != 'ok'}
            record['summary']['status'] = 'running'
            record['summary']['execution_capacity']['gpu_uuid'] = lease.gpu_uuid
            record['last_contact'] = time.monotonic()
            atomic_json(directory / 'session.json', record['summary'])
            return {**service._public(record), 'token': token}
    except Exception:
        service._end(record, 'failed', 'remote_native_initialization_failed')
        raise


@contextmanager
def _promotion_guards(original, verified):
    # The capture owns the recording and the publication owns its normalized
    # dataset. Both lifetimes cover the same metadata and filesystem promotion.
    with original.handle.ownership_guard(), verified.handle.ownership_guard():
        original.assert_current()
        verified.assert_current()
        yield


def publish(service, record, episode_path):
    """Remote array validation/normalization, followed by fenced metadata promotion."""
    from local_platform.cluster_execution.runner import stage_tree
    cluster, spec = service.manager.cluster_execution, record['spec']
    identity = spec.get('cluster', {})
    profile = cluster.profile_for('capture', route=identity['route'])
    if identity.get('profile_sha256') != profile.sha256 or identity.get('image_digest') != profile.image:
        raise HTTPException(409, '目标采集镜像或资源 profile 已改变，结果不能发布')
    receipt = cluster.executor.store.get(identity['preflight_attempt_id'])
    if (receipt['state'] != 'succeeded' or not receipt['cleanup_complete']
            or receipt['result_sha256'] != identity['preflight_result_sha256']):
        raise HTTPException(409, '目标镜像采集资格预检证据不可用')
    with record['remote_capture'].handle.wait(timeout=60) as original:
        original.assert_current()
        publication_profile = cluster.profile_for('capture.publish', route='capture_publication')
        generation = service.generation
        document = {'schema': 'cluster-capture-publication.v1',
            'cluster': {'image_digest': publication_profile.image, 'profile_sha256': publication_profile.sha256},
            'spec': spec, 'episode_path': episode_path,
            'capture_attempt_id': original.attempt['attempt_id'], 'capture_artifacts_sha256': original.manifest['sha256'],
            'families': generation._families(), 'aliases': generation._family_aliases()}
        if 'recording_receipt' in record:
            document['recording_receipt'] = record['recording_receipt']
        inputs = stage_tree(record['directory'] / 'output', 'capture')
        inputs['publication.json'] = canonical(document)
        with RemoteWorkerRunner(cluster).run('capture_publication', spec['id'], 'capture.publish',
            {'document': {'$input': 'publication.json'}, 'capture_directory': {'$input': 'capture'}},
            inputs=inputs, route='capture_publication', cancelled=lambda: service.stop.is_set()
                or not record.get('owned') or bool(record.get('ending'))) as verified:
            return _publish_verified(service, record, original, verified)


def _publish_verified(service, record, original, verified):
    from local_platform.data_assets.manifest import read_manifest

    spec, generation = record['spec'], service.generation
    value, manifest = verified.result, verified.result['manifest']
    expected = {'id': 'dataset-' + spec['id'], 'capture_id': spec['id'], 'task_id': spec['recipe']['task_id'],
                'capture_code_sha256': spec['capture_code_sha256'], 'execution': spec['recipe']['execution']}
    receipt = record.get('recording_receipt')
    if receipt:
        expected.update(recording_sha256=receipt['recording_sha256'], source_episode_sha256=receipt['episode_sha256'],
                        seed=spec['request']['seed'], recipe_identity_sha256=spec['recipe']['identity_sha256'])
    if (any(manifest.get(key) != item for key, item in expected.items())
            or value.get('capture_attempt_id') != original.attempt['attempt_id']
            or value.get('capture_artifacts_sha256') != original.manifest['sha256']):
        raise ValueError('Remote capture publication belongs to different frozen input evidence')
    staging = generation.root / ('.capture-publication-' + uuid.uuid4().hex)
    try:
        # Copy and hash large artifacts without holding the session's terminal
        # guard. Cancellation can finish during this work, but nothing here is
        # visible as a published dataset.
        verified.copy_tree(value['dataset_prefix'], staging)
        with service._end_guard(record):
            service._assert_current(record)
            original.assert_current()
            verified.assert_current()
            with generation.lock:
                aliases = generation._merge_aliases(value['aliases'])
                destination = generation.datasets / manifest['id']
                if destination.exists():
                    if read_manifest(destination) != manifest:
                        raise ValueError('Existing capture dataset differs from sealed publication')
                    verified.verify_tree(value['dataset_prefix'], destination)
                with _promotion_guards(original, verified):
                    service._assert_current(record)
                    if receipt:
                        service._journal_publication(record, manifest['episodes'][0]['sha256'])
                    if generation.dataset_assets is not None:
                        generation.dataset_assets.reserve_families(value['families'])
                    families = generation._merge_families(value['families'])
                    generation.records.write(generation.root / 'source-families.json', families)
                    generation.records.write(generation.root / 'source-family-aliases.json', aliases)
                    if not destination.exists():
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        staging.rename(destination)
                    if getattr(generation, "domain_files", None) is not None:
                        verified.bind_published_tree(value["dataset_prefix"], destination, generation.domain_files)
                    service._publication_committed(record, manifest)
            generation._link_dataset(manifest)
        return manifest
    finally:
        shutil.rmtree(staging, ignore_errors=True)
