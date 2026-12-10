"""Bounded native asset diagnostics with immutable input and separate stage evidence."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
from contextvars import ContextVar
import uuid

from fastapi import HTTPException

from local_platform.persistence.domain import local_statement
from ..native.worker_identity import worker_code_identity
from ..native.service_gate import ConcurrentServiceGate
from ..worker_resources import cpu_lease, reap_process

from ..resources.service import reference
from .ownership import active_child, recover_detached, report_writer
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

ROOT = Path(__file__).resolve().parents[2]
MAX_RESULT = 18 * 1024**2
MAX_GEOMETRY = 16 * 1024**2
MAX_REPORT = 1024**2
STAGING_OWNER = '.asset-inspection-owner.json'


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def now():
    return datetime.now(timezone.utc).isoformat()


def inspection_error(exc, limit=1200):
    detail = exc.detail if isinstance(exc, HTTPException) else exc
    if isinstance(detail, dict) and 'message' in detail:
        return {'error': str(detail['message'])[:limit],
                **({'node_ids': detail['node_ids']} if detail.get('node_ids') else {})}
    return {'error': str(detail)[:limit]}


class AssetInspectionService:
    inspection_type = 'asset'
    result_schema = 'asset-native-inspection.v1'
    worker_module = 'local_platform.asset_inspection.worker'
    directory_name = 'asset-inspections'
    directory_env = 'SIM_PLATFORM_ASSET_WORK_DIR'
    python_env = 'SIM_PLATFORM_ASSET_PYTHON'

    def __init__(self, files, data_dir, *, runner=None, capacity=None):
        self.files = files
        self.capacity = capacity
        self.resources = files.resources
        self.repo = files.repository
        self.directory = Path(os.environ.get(self.directory_env, str(Path(data_dir) / self.directory_name)))
        self.directory.mkdir(parents=True, exist_ok=True)
        self.directory = self.directory.resolve()
        self.owner_gate = ConcurrentServiceGate(self.directory / 'worker.lock')
        self.execution_lease = ContextVar('inspection_lease_' + str(id(self)), default=None)
        self.processes, self.pending_leases = {}, {}
        self.stop = threading.Event()
        self.python = os.environ.get(self.python_env, os.environ.get('SIM_PLATFORM_RESOURCE_PYTHON', sys.executable))
        self.runner = runner or self._run_worker
        from local_platform.persistence.business_queue import for_capacity
        from .jobs import InspectionJobs
        self.jobs = InspectionJobs(self) if self.inspection_type == 'asset' and for_capacity(capacity) else None
        with self.repo.transaction():
            local_statement(self.repo.db, '''CREATE TABLE IF NOT EXISTS asset_inspections (
                id TEXT PRIMARY KEY,version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL, document TEXT NOT NULL
            )''')
            local_statement(self.repo.db, '''CREATE TABLE IF NOT EXISTS asset_inspection_geometry (
                report_id TEXT PRIMARY KEY REFERENCES asset_inspections(id) ON DELETE CASCADE,
                sha256 TEXT NOT NULL,body BLOB NOT NULL
            )''')
            local_statement(self.repo.db, '''CREATE TABLE IF NOT EXISTS asset_inspection_cleanup (
                report_id TEXT PRIMARY KEY REFERENCES asset_inspections(id) ON DELETE CASCADE,
                document TEXT NOT NULL
            )''')
            local_statement(self.repo.db, 'CREATE INDEX IF NOT EXISTS asset_inspection_versions ON asset_inspections(version_id,created_at)')
        if capacity is not None and getattr(capacity, 'public_admission', False) is not True and capacity.snapshot()['status'] != 'unavailable':
            try:
                with self._gate(): pass
            except HTTPException as exc:
                if exc.status_code != 409: raise

    def _recover(self):
        with self.repo.lock:
            rows = self.repo.db.execute("""SELECT document FROM asset_inspections WHERE
                coalesce(json_extract(document,'$.inspection_type'),'asset')=? AND
                (json_extract(document,'$.status')='running' OR
                json_extract(document,'$.staging_cleanup.status')='retained' OR
                (json_extract(document,'$.staging_cleanup.status')='detached' AND
                 json_extract(document,'$.staging_directory_id')=?))""",
                (self.inspection_type, self.owner_gate.directory_id)).fetchall()
        blocked = False
        for row in rows:
            report = json.loads(row[0])
            if self.owner_gate.directory_id and report.get('staging_directory_id') != self.owner_gate.directory_id:
                if report.get('staging_writer') and report['status'] == 'running':
                    recover_detached(self.repo, report['id'], self.owner_gate.directory_id, now())
                    continue
                # Legacy cluster reports carry only a path. The actual marker
                # must identify this report on this volume before its recovery.
                staging = report.get('staging') or {}
                name = 'request-' + report['id']
                if (report.get('staging_directory_id') or staging.get('root') != str(self.directory)
                        or staging.get('name') != name or Path(name).name != name):
                    continue
                scratch = self.directory / name
                marker = scratch / STAGING_OWNER
                try:
                    owned = (not scratch.is_symlink() and not marker.is_symlink() and marker.is_file()
                             and marker.stat().st_size <= 1024 and json.loads(marker.read_bytes())
                             == {'report_id': report['id'], 'owner': staging.get('owner')})
                except (OSError, ValueError):
                    owned = False
                if not owned:
                    continue
            writer = report.get('staging_writer')
            if writer:
                with self.repo.lock:
                    if active_child(self.repo, writer['scope'], writer['source_id']):
                        continue
            if report['status'] == 'running':
                report.update(status='interrupted', finished_at=now(), error='上次原生检查已中断，请显式重新检查')
            cleaned = self._cleanup_staging(report) if 'staging' in report else True
            blocked |= not cleaned
            with self.repo.transaction():
                self.repo.db.execute('UPDATE asset_inspections SET document=? WHERE id=?', (encoded(report).decode(), report['id']))
                if cleaned: self.repo.unpin('asset_inspection', report['id'])
        if blocked:
            raise HTTPException(409, '中断检查的暂存目录尚未安全清理；已保留文件、清单及版本保护引用')

    def _save_report(self, report):
        with self.repo.transaction():
            self.repo.db.execute('UPDATE asset_inspections SET document=? WHERE id=?', (encoded(report).decode(), report['id']))

    def _create_staging(self, report):
        # Commit ownership before mkdir: a crash cannot leave an untracked copy.
        report['staging'] = {'name': 'request-' + report['id'], 'root': str(self.directory),
                             'owner': uuid.uuid4().hex}
        self._save_report(report)
        scratch = self.directory / report['staging']['name']
        scratch.mkdir(mode=0o700)
        with (scratch / STAGING_OWNER).open('xb') as stream:
            stream.write(encoded({'report_id': report['id'], 'owner': report['staging']['owner']}))
        return scratch

    def _cleanup_staging(self, report):
        """Delete only owned, idle scratch after a durable per-file inventory.

        The directory gate excludes other service instances and old children.
        Sibling jobs may share it; normal cleanup additionally requires this
        job's process group to be reaped. Recovery enters with no active jobs.
        """
        if self._gate_fd is None:
            raise RuntimeError('Staging cleanup requires the native service owner gate')
        lease = self.execution_lease.get()
        with self.owner_gate.lock:
            if lease is not None and lease.id in self.processes:
                report['staging_cleanup'] = {'status': 'retained', 'diagnosis': 'Native process group has not been reaped'}
                return False
        try:
            ownership = report['staging']
            if (ownership['root'] != str(self.directory) or ownership['name'] != 'request-' + report['id']
                    or Path(ownership['name']).name != ownership['name']):
                raise ValueError('Staging ownership does not match this service directory')
            scratch = self.directory / ownership['name']
            if scratch.is_symlink(): raise ValueError('Staging directory is a symlink')
            with self.repo.lock:
                row = self.repo.db.execute('SELECT document FROM asset_inspection_cleanup WHERE report_id=?', (report['id'],)).fetchone()
            inventory = json.loads(row[0]) if row else None
            if scratch.exists():
                marker = scratch / STAGING_OWNER
                if not marker.exists() and not any(scratch.iterdir()):
                    pass  # Crash after mkdir but before the ownership marker.
                elif (marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 1024
                      or json.loads(marker.read_bytes()) != {'report_id': report['id'], 'owner': ownership['owner']}):
                    # A partial cleanup may already have removed the marker.
                    if inventory is None or inventory.get('status') != 'deleting' or marker.exists():
                        raise ValueError('Staging ownership marker is missing or changed')
            if inventory is None:
                entries = []
                total_bytes = 0
                retained = {}
                if scratch.exists():
                    record = self._record(report['resource']['resource_id'], report['resource']['version_id'])
                    retained = {'files/' + item['path']: item for item in self._input_files(record)}
                    for directory, subdirs, names in os.walk(scratch, followlinks=False):
                        if any((Path(directory) / name).is_symlink() for name in subdirs):
                            raise ValueError('Staging contains a directory symlink')
                        for name in sorted(names):
                            path = Path(directory) / name
                            info = path.lstat()
                            if not stat.S_ISREG(info.st_mode): raise ValueError('Staging contains a non-regular file')
                            total_bytes += info.st_size
                            if len(entries) >= 2048 or total_bytes > 2 * 1024**3:
                                raise ValueError('Staging cleanup exceeds its file or byte bound')
                            digest = hashlib.sha256()
                            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                                for chunk in iter(lambda: stream.read(1024**2), b''): digest.update(chunk)
                                after = os.fstat(stream.fileno())
                                if any(getattr(after, key) != getattr(info, key) for key in
                                       ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')):
                                    raise ValueError('Staging file changed during inventory')
                            relative = path.relative_to(scratch).as_posix()
                            item = {'path': relative, 'size_bytes': info.st_size, 'device': info.st_dev,
                                    'inode': info.st_ino, 'mtime_ns': info.st_mtime_ns, 'ctime_ns': info.st_ctime_ns,
                                    'sha256': digest.hexdigest()}
                            if relative in retained:
                                # The persistent blob is the retained input; verify it
                                # independently before removing the worker's copy.
                                with self.files.open_verified(retained[relative]): pass
                                item['retained_blob_sha256'] = retained[relative]['sha256']
                            entries.append(item)
                inventory = {'schema_version': 'asset-inspection-cleanup.v1', 'report_id': report['id'],
                             'status': 'deleting', 'created_at': now(), 'files': entries,
                             'reason': 'Native worker finished or was interrupted; no live gate holder remains'}
                raw = encoded(inventory)
                if len(raw) > MAX_REPORT: raise ValueError('Staging cleanup inventory exceeds 1 MiB')
                with self.repo.transaction():
                    self.repo.db.execute('INSERT INTO asset_inspection_cleanup VALUES(?,?)', (report['id'], raw.decode()))
            allowed = {item['path'] for item in inventory['files']}
            if scratch.exists():
                for directory, subdirs, names in os.walk(scratch, followlinks=False):
                    if any((Path(directory) / name).is_symlink() for name in subdirs):
                        raise ValueError('Staging changed after inventory')
                    if any((Path(directory) / name).relative_to(scratch).as_posix() not in allowed for name in names):
                        raise ValueError('Staging gained a file after inventory')
                for item in inventory['files']:
                    path = scratch / item['path']
                    try: info = path.lstat()
                    except FileNotFoundError: continue  # Resume a durable interrupted cleanup.
                    if (not stat.S_ISREG(info.st_mode) or any(getattr(info, attr) != item[key] for attr, key in
                            (('st_size', 'size_bytes'), ('st_dev', 'device'), ('st_ino', 'inode'),
                             ('st_mtime_ns', 'mtime_ns'), ('st_ctime_ns', 'ctime_ns')))):
                        raise ValueError('Staging file changed after inventory')
                    path.unlink()
                for directory, _, _ in os.walk(scratch, topdown=False, followlinks=False): Path(directory).rmdir()
            inventory.update(status='completed', finished_at=now())
            with self.repo.transaction():
                self.repo.db.execute('UPDATE asset_inspection_cleanup SET document=? WHERE report_id=?', (encoded(inventory).decode(), report['id']))
            report['staging_cleanup'] = {'status': 'completed', 'file_count': len(inventory['files']),
                'bytes_removed': sum(item['size_bytes'] for item in inventory['files']),
                'inventory_sha256': hashlib.sha256(encoded(inventory)).hexdigest()}
            return True
        except (HTTPException, OSError, ValueError, TypeError, KeyError) as exc:
            report['staging_cleanup'] = {'status': 'retained', 'diagnosis': str(exc)[:1000]}
            return False

    @property
    def _gate_fd(self):
        return self.owner_gate.descriptor

    @contextmanager
    def _gate(self):
        with self.owner_gate.claim(self.capacity, self._recover,
                                   staging_directory=getattr(self.capacity, 'cluster_execution', None) is not None):
            yield

    @contextmanager
    def _execution(self, identifier):
        with self._gate(), cpu_lease(self.capacity, self.inspection_type + '_inspection', identifier,
                                     cancel=self.stop, pending=self.pending_leases) as lease:
            token = self.execution_lease.set(lease)
            try:
                yield lease
            finally:
                self.execution_lease.reset(token)

    def _assert_execution(self, *, failed_report=False):
        lease = self.execution_lease.get()
        if lease is None:
            raise RuntimeError('Native publication requires an active resource lease')
        if failed_report and getattr(lease, 'remote', False):
            lease.assert_current(failed_report=True)
        else:
            lease.assert_current()
        return lease

    def _concurrency(self):
        from local_platform.execution_capacity.configuration import dispatch_workers
        snapshot = self.capacity.snapshot() if self.capacity is not None else None
        return dispatch_workers(snapshot) if snapshot and snapshot['cpu_slots'] is not None else None

    def start(self):
        self.stop.clear()
        self.recover_idle()
        if self.jobs is not None and self.inspection_type == 'asset' and getattr(self.capacity, 'public_admission', False) is not True:
            self.jobs.start()

    def recover_idle(self):
        with self._gate():
            pass

    def close(self):
        self.stop.set()
        if self.jobs is not None and self.jobs.pool is not None:
            self.jobs.pool.close(timeout=75)
            self.jobs.pool = None
        with self.owner_gate.lock:
            processes = tuple(self.processes.items())
        for identifier, process in processes:
            reap_process(process)
            with self.owner_gate.lock:
                self.processes.pop(identifier, None)
        with self.owner_gate.lock:
            if self.owner_gate.users:
                raise RuntimeError('Native requests are still publishing; retain control-plane ownership')
        for identifier, lease in tuple(self.pending_leases.items()):
            lease.release('failed')
            self.pending_leases.pop(identifier)

    def _format(self, record):
        data = record['data']
        if record['kind'] == 'asset':
            if data['format'] not in {'mjcf', 'urdf'}:
                raise HTTPException(422, '当前原生资产检查仅支持具备文件的MJCF或URDF；GLB使用视觉预览')
            if data['units'] != 'm':
                raise HTTPException(422, '原生加载按米解释模型；请先提供明确转换为米的引擎适配文件')
            return data['format']
        if data['engine'] != 'mujoco':
            raise HTTPException(422, '当前资产原生检查仅接入MuJoCo')
        suffix = Path(data['entrypoint'] or '').suffix.lower()
        if suffix not in {'.xml', '.urdf'}:
            raise HTTPException(422, 'MuJoCo适配文件入口需为MJCF XML或URDF')
        return 'urdf' if suffix == '.urdf' else 'mjcf'

    def _record(self, resource_id, version_id):
        return self.files.record(resource_id, version_id)

    def _check_limits(self, record):
        self.files.check_limits(record)

    def _check(self, record):
        return self.files.check(record['resource_id'], record['version_id'])

    def _input_files(self, record):
        return record['data']['files']

    def _report_settings(self, settings):
        return settings

    def _request(self, record, package, steps, settings):
        if settings is not None:
            raise HTTPException(422, '资产检查不接受额外执行配置')
        request = {'entrypoint': str(package / record['data']['entrypoint']), 'steps': steps}
        if record['kind'] == 'adaptation': request['expected_engine_version'] = record['data']['engine_version']
        return request

    def _run_worker(self, request, scratch):
        lease = self._assert_execution()
        request = dict(request, implementation_sha256=worker_code_identity(self.worker_module, ROOT))
        if getattr(lease, 'remote', False):
            from copy import deepcopy
            from local_platform.cluster_execution.runner import stage_tree
            handlers = {'local_platform.asset_inspection.worker': 'cli.resource_inspection',
                        'local_platform.scene_composition.worker': 'cli.scene_composition',
                        'local_platform.composed_tasks.worker': 'cli.composed_tasks'}
            portable = deepcopy(request)
            package = scratch / 'files'
            def reference(value):
                path = Path(value)
                if not path.is_relative_to(package):
                    raise ValueError('Inspection input is outside its newly staged file package')
                return {'$input': 'files/' + path.relative_to(package).as_posix()}
            if 'entrypoint' in portable:
                portable['entrypoint'] = reference(portable['entrypoint'])
            composition = portable.get('composition', portable)
            if 'package_root' in composition:
                if Path(composition['package_root']) != package:
                    raise ValueError('Inspection package differs from its staged inputs')
                composition['package_root'] = {'$input': '.'}
                for node in composition['nodes']:
                    if node.get('entrypoint'):
                        node['entrypoint'] = reference(node['entrypoint'])
            result = lease.run(handlers[self.worker_module],
                {'request': portable, 'result_path': {'$output': 'result.json'}},
                inputs=stage_tree(package, 'files'), timeout=65, allow_failure=True)
            try:
                failed = result.attempt['state'] != 'succeeded'
                lease.assert_current(failed_report=failed)
                value = result.json('result.json', MAX_RESULT)
                if failed:
                    if not isinstance(value, dict):
                        raise HTTPException(502, '原生检查 worker 失败，封存的诊断格式无效')
                    stage = value.get('engine_load')
                    diagnosis = stage.get('diagnosis') if isinstance(stage, dict) else value.get('error')
                    raise HTTPException(502, '原生检查 worker 失败：' + str(diagnosis or result.result.get('error', '无阶段诊断'))[:1000])
                return value
            finally:
                result.close()
        env = allowed_environment(PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(ROOT),
                   SIM_PLATFORM_ASSET_PARENT_PID=str(os.getpid()))
        env = lease.child_environment(env)
        if self.worker_module == 'local_platform.composed_tasks.worker' and request.get('render'):
            from local_platform.native.software_egl_driver import software_environment
            env.update(software_environment())
        input_path, result_path = scratch / 'request.json', scratch / 'result.json'
        input_path.write_bytes(encoded(request))
        process = None
        try:
            with (scratch / 'stderr.log').open('wb') as stderr:
                with self.owner_gate.lock:
                    if self.stop.is_set():
                        raise RuntimeError('Native inspection service is stopping')
                    lease.assert_current()
                    process = SupervisedProcess([self.python, '-m', self.worker_module, str(input_path), str(result_path)],
                                               receipt_path=self.directory / ('cleanup-' + uuid.uuid4().hex + '.json'), discard_receipt=True,
                                               started=lambda child: self.processes.__setitem__(lease.id, child),
                                               parent_pid_env='SIM_PLATFORM_ASSET_PARENT_PID',
                                               cwd=scratch, env=env, stdout=subprocess.DEVNULL, stderr=stderr,
                                               start_new_session=True, pass_fds=(*lease.pass_fds, self._gate_fd))
                    self.processes[lease.id] = process
                process.wait(timeout=65)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(503, '资产原生worker不可用或超时：' + type(exc).__name__) from exc
        finally:
            if process is None:
                with self.owner_gate.lock:
                    process = self.processes.get(lease.id)
            if process is not None:
                reap_process(process)
                with self.owner_gate.lock:
                    self.processes.pop(lease.id, None)
        lease.assert_current()
        if process.returncode or not result_path.is_file() or result_path.stat().st_size > MAX_RESULT:
            with (scratch / 'stderr.log').open('rb') as stream:
                stream.seek(max(0, (scratch / 'stderr.log').stat().st_size - 1000)); tail = stream.read(1000).decode(errors='replace')
            raise HTTPException(502, f'资产原生worker未返回完整有界结果(exit={process.returncode})：{tail}')
        try:
            return json.loads(result_path.read_bytes(), parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite JSON')))
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(502, '资产原生worker返回无效结果') from exc

    def initial_report(self, resource_id, version_id, steps, settings=None):
        if type(steps) is not int or not 1 <= steps <= 100:
            raise HTTPException(422, '检查步数必须为1到100的整数')
        record = self._record(resource_id, version_id)
        format = self._format(record)
        self._check_limits(record)
        report = {'id': 'ain-' + uuid.uuid4().hex, 'resource': reference(record), 'created_at': now(),
                  'status': 'running', 'format': format, 'inspection_type': self.inspection_type,
                  'settings': self._report_settings(settings), 'task_execution': 'not_checked',
                  'engine_load': {'status': 'not_checked'}, 'physics': {'status': 'not_checked', 'requested_steps': steps},
                  'limitations': ['原生加载和短步有限数值检查不等于控制器兼容或任务判据验证', '几何预览对应编译后的初始状态，不是物理检查结束状态']}
        return record, report

    def inspect(self, resource_id, version_id, steps=10, *, settings=None, request_id=None):
        record, report = self.initial_report(resource_id, version_id, steps, settings)
        if request_id is not None:
            report['request_id'] = request_id
        with self._execution(request_id or report['id']) as lease, report_writer(
            self.repo, report, self.owner_gate.directory_id, lease
        ):
            with self.repo.transaction():
                self._assert_execution()
                self._record(resource_id, version_id)
                self.repo.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)', (report['id'], version_id, report['created_at'], encoded(report).decode()))
                self.repo.pin('asset_inspection', report['id'], version_id)
            geometry_bytes = None
            try:
                check = self._check(record)
                report['static_check'] = {'id': check['id'], 'status': check['status'], 'checker_sha256': check['checker_sha256']}
                if 'components' in check: report['static_check']['components'] = check['components']
                if check['status'] != 'passed':
                    raise HTTPException(422, '文件完整性或静态依赖检查未通过：' + str(check.get('error', check['status'])))
                try:
                    scratch = self._create_staging(report)
                    package = scratch / 'files'; package.mkdir()
                    for file in self._input_files(record):
                        path = package / file['path']
                        try: path.parent.mkdir(parents=True, exist_ok=True)
                        except OSError as exc: raise HTTPException(422, '资源文件路径结构冲突，无法构建独立加载目录') from exc
                        size, sha = 0, hashlib.sha256()
                        with self.files.open_verified(file) as source, path.open('xb') as target:
                            for chunk in iter(lambda: source.read(1024**2), b''):
                                size += len(chunk)
                                if size > file['size_bytes']: raise HTTPException(409, '复制期间资源文件长度发生变化')
                                sha.update(chunk); target.write(chunk)
                        if size != file['size_bytes'] or sha.hexdigest() != file['sha256']:
                            raise HTTPException(409, '复制期间资源文件内容发生变化')
                        path.chmod(0o444)
                    request = self._request(record, package, steps, settings)
                    result = self.runner(request, scratch)
                finally:
                    self._cleanup_staging(report)
                if not isinstance(result, dict) or result.get('schema_version') != self.result_schema:
                    raise HTTPException(502, '资产原生worker结果版本不符')
                if len(encoded(result)) > MAX_RESULT: raise HTTPException(502, '资产原生worker结果超过大小限制')
                candidate = dict(report)
                for key in ('engine_load', 'physics', 'model'):
                    if key not in result or not isinstance(result[key], dict):
                        raise HTTPException(502, '资产原生worker缺少阶段结果')
                    candidate[key] = result[key]
                if candidate['engine_load'].get('status') not in {'passed', 'failed'} or candidate['physics'].get('status') not in {'passed', 'failed', 'not_checked'}:
                    raise HTTPException(502, '资产原生worker阶段状态无效')
                identity = result.get('runtime_identity')
                if (not isinstance(identity, dict) and not ('runtime_identity' in result and identity is None
                        and candidate['engine_load']['status'] == 'failed'
                        and candidate['physics']['status'] == 'not_checked')):
                    raise HTTPException(502, '资产原生worker缺少运行身份')
                candidate['runtime_identity'] = identity
                geometry = result.get('geometry')
                if not isinstance(geometry, dict) or geometry.get('schema_version') != 'mujoco-geometry.v1':
                    raise HTTPException(502, '资产原生worker缺少几何数据')
                geometry_bytes = encoded(geometry)
                if len(geometry_bytes) > MAX_GEOMETRY: raise HTTPException(413, '原生几何预览超过16 MiB上限')
                candidate['geometry'] = {'sha256': hashlib.sha256(geometry_bytes).hexdigest(), 'byte_count': len(geometry_bytes),
                    'complete': bool(geometry.get('complete')), 'omitted_geoms': geometry.get('omitted_geoms', []),
                    'url': '/api/' + self.directory_name + '/reports/' + report['id'] + '/geometry'}
                candidate['limitations'] = report['limitations'] + list(result.get('limitations', []))
                if 'error' in result: candidate['error'] = str(result['error'])[:1000]
                candidate['status'] = 'completed'
                if len(encoded(candidate)) > MAX_REPORT: raise HTTPException(413, '原生属性报告超过1 MiB上限')
                report = candidate
            except (HTTPException, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
                report.update(status='failed', **inspection_error(exc))
                report.pop('geometry', None); geometry_bytes = None
            finally:
                report['finished_at'] = now()
                with self.repo.transaction():
                    self._assert_execution(failed_report=report['status'] == 'failed')
                    if report.get('staging_cleanup', {}).get('status') != 'retained':
                        self.repo.unpin('asset_inspection', report['id'])
                    self.repo.db.execute('UPDATE asset_inspections SET document=? WHERE id=?', (encoded(report).decode(), report['id']))
                    if geometry_bytes is not None:
                        self.repo.db.execute('INSERT INTO asset_inspection_geometry VALUES(?,?,?)', (report['id'], report['geometry']['sha256'], geometry_bytes))
                    if request_id is not None and report['status'] in {'completed', 'failed'}:
                        self.jobs.finish(request_id, report)
                    self.repo.db.execute('''DELETE FROM asset_inspections WHERE version_id=? AND
                        coalesce(json_extract(document,'$.staging_cleanup.status'),'') NOT IN ('retained','detached') AND
                        json_extract(document,'$.status') <> 'running' AND
                        NOT EXISTS (SELECT 1 FROM resource_external_references e WHERE e.owner_id=asset_inspections.id) AND
                        id NOT IN (SELECT id FROM asset_inspections WHERE version_id=? ORDER BY created_at DESC,id DESC LIMIT 10)''', (version_id, version_id))
            return report

    def history(self, resource_id, version_id):
        self._record(resource_id, version_id)
        with self.repo.lock:
            reports = [json.loads(row[0]) for row in self.repo.db.execute("""SELECT document FROM asset_inspections
                WHERE version_id=? AND json_extract(document,'$.request_id') IS NULL
                ORDER BY created_at DESC,id DESC LIMIT 10""", (version_id,))]
        if self.jobs:
            reports.extend(self.jobs.recent(version_id))
            reports.sort(key=lambda r: (r['created_at'],r['id']), reverse=True)
        return {'items': reports[:10]}

    def geometry(self, report_id):
        with self.repo.lock:
            row = self.repo.db.execute('SELECT g.sha256,g.body,a.document FROM asset_inspection_geometry g JOIN asset_inspections a ON a.id=g.report_id WHERE report_id=?', (report_id,)).fetchone()
        if row is None: raise HTTPException(404, '几何预览不存在或所属资源版本已删除')
        data = row[1]; report = json.loads(row[2]); ref = report['resource']
        if report.get('inspection_type', 'asset') != self.inspection_type:
            raise HTTPException(404, '此入口没有该检查的几何预览')
        if reference(self._record(ref['resource_id'], ref['version_id'])) != ref or len(data) > MAX_GEOMETRY or hashlib.sha256(data).hexdigest() != row[0] or row[0] != report['geometry']['sha256']:
            raise HTTPException(409, '几何预览或资源身份校验失败')
        return json.loads(data)
