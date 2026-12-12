"""Durable task/instance evidence using privately staged, immutable scene inputs."""
import hashlib
import json
import math
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

from local_platform.persistence.domain import local_statement
from ..asset_inspection.service import encoded, inspection_error, now
from ..resources.service import reference, digest
from ..resources.models import InitialState
from ..scene_composition.service import SceneCompositionService
from .contract import TEMPLATE_ID, default_task_data, validate_task

MAX_RESULT = 2 * 1024**2


class ComposedTaskService(SceneCompositionService):
    inspection_type = 'composed_task'
    result_schema = 'composed-task-execution.v1'
    worker_module = 'local_platform.composed_tasks.worker'
    directory_name = 'composed-tasks'
    directory_env = 'SIM_PLATFORM_COMPOSED_TASK_WORK_DIR'
    python_env = 'SIM_PLATFORM_COMPOSED_TASK_PYTHON'

    def __init__(self, files, data_dir, *, runner=None, capacity=None):
        super().__init__(files, data_dir, runner=runner, capacity=capacity)
        with self.repo.transaction():
            local_statement(self.repo.db, '''CREATE TABLE IF NOT EXISTS composed_task_instances (
                version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
                content_sha256 TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL
            )''')

    @staticmethod
    def _checker_identity():
        return hashlib.sha256(encoded({'composition_checker': SceneCompositionService._checker_identity(),
            'service': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'contract': hashlib.sha256(Path(__file__).with_name('contract.py').read_bytes()).hexdigest()})).hexdigest()

    def _record(self, resource_id, version_id):
        record = self.resources.get(resource_id, version_id)
        if record['kind'] not in {'scene', 'task', 'instance'}:
            raise HTTPException(422, '组合任务入口需要场景、任务或实例版本')
        return record

    def _scene(self, record):
        if record['kind'] == 'instance': record = self._resolve(record['data']['task'], 'task')
        if record['kind'] == 'task': record = self._resolve(record['data']['scene'], 'scene')
        return record

    def _components(self, record):
        return super()._components(self._scene(record))

    def _compile(self, ref):
        task = self._resolve(ref, 'task')
        scene = self._scene(task)
        try: validate_task(task['data'], scene['data'])
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(422, '组合任务配置不受支持：' + str(exc)[:1200]) from exc
        self._check_limits(scene)
        return task, scene

    def capabilities(self):
        defaults = default_task_data({'kind': 'scene', 'resource_id': 'scene', 'version_id': 'version',
                                      'content_sha256': '0'*64}, 'robot', 'object', 'goal')
        return {'template_id': TEMPLATE_ID, 'task_defaults': defaults,
                'limits': {'max_steps': 600, 'concurrency': self._concurrency(), 'timeout_seconds': 65,
                           'max_result_bytes': MAX_RESULT},
                'purpose': 'configuration_trial', 'native_saved_state': True,
                'execution': 'local_subprocess', 'automatic_retry': False, 'durable_queue': False,
                'limitations': ['需显式匹配真实模型的关节、执行器、TCP和物体绑定',
                    '配置试运行不属于模型评测或官方Benchmark成绩',
                    '当前仅支持有边界的七轴位置控制推物任务；控制器不能证明任意场景可解']}

    def create_task(self, *, name, scene, robot_node_id, object_node_id, goal_node_id,
                    initialization_parameters=None, success_parameters=None, max_steps=None):
        with self.repo.transaction():
            record = self._resolve(scene, 'scene')
            data = default_task_data(scene, robot_node_id, object_node_id, goal_node_id)
            data['initialization']['mode'] = 'sampled' if record['data']['randomization'] else 'fixed'
            if initialization_parameters is not None:
                data['initialization']['parameters'] = initialization_parameters
            if success_parameters is not None:
                data['success']['parameters'] = {**success_parameters, 'object_node_id': object_node_id,
                                                 'goal_node_id': goal_node_id}
            if max_steps is not None: data['max_steps'] = max_steps
            try: validate_task(data, record['data'])
            except (ValueError, TypeError, KeyError) as exc:
                raise HTTPException(422, '组合任务配置不受支持：' + str(exc)[:1200]) from exc
            self._check_limits(record)
            return self.resources._create({'kind': 'task', 'name': name, 'data': data})

    def validate(self, ref):
        with self.repo.lock:
            task, scene = self._compile(ref)
            return {'status': 'configuration_supported', 'native_checked': False,
                    'task': reference(task), 'scene': reference(scene), 'template_id': TEMPLATE_ID}

    def _instance(self, ref):
        instance = self._resolve(ref, 'instance')
        row = self.repo.db.execute('SELECT content_sha256,snapshot_sha256 FROM composed_task_instances WHERE version_id=?',
                                  (instance['version_id'],)).fetchone()
        if row is None or row[0] != instance['content_sha256']:
            raise HTTPException(409, '实例没有本机组合任务采样资格；复制或导入后须重新采样')
        config = instance['data']['static_configuration']
        snapshot = config.get('native_snapshot')
        if digest(snapshot) != row[1]: raise HTTPException(409, '实例原生初态摘要不匹配')
        task, scene = self._compile(instance['data']['task'])
        if config.get('template_id') != TEMPLATE_ID or config.get('scene') != reference(scene):
            raise HTTPException(409, '实例静态配置与固定任务场景不匹配')
        return instance, task, scene, snapshot

    def _stage_inputs(self, report, scene):
        scratch = self._create_staging(report)
        package = scratch / 'files'; package.mkdir()
        for item in self._input_files(scene):
            path = package / item['path']
            path.parent.mkdir(parents=True, exist_ok=True)
            sha, size = hashlib.sha256(), 0
            with self.files.open_verified(item) as source, path.open('xb') as target:
                for chunk in iter(lambda: source.read(1024**2), b''):
                    size += len(chunk)
                    if size > item['size_bytes']: raise HTTPException(409, '暂存期间输入长度变化')
                    sha.update(chunk); target.write(chunk)
            if size != item['size_bytes'] or sha.hexdigest() != item['sha256']:
                raise HTTPException(409, '暂存期间输入摘要变化')
            path.chmod(0o444)
        return scratch, package

    @staticmethod
    def _sample_evidence(result, task, seed):
        snapshot, identity = result['snapshot'], result['runtime_identity']
        if (not isinstance(identity, dict) or identity.get('sha256') != digest({k: v for k, v in identity.items() if k != 'sha256'})
                or not isinstance(identity.get('sources'), dict) or not identity['sources']
                or not isinstance(identity.get('versions'), dict) or not identity['versions']):
            raise HTTPException(502, '原生运行身份缺失或摘要不匹配')
        if (not isinstance(snapshot, dict) or snapshot.get('schema_version') != 'composed-task-state.v1'
                or snapshot.get('spec') != 'mjSTATE_INTEGRATION'
                or snapshot.get('sha256') != digest({k: v for k, v in snapshot.items() if k != 'sha256'})
                or snapshot.get('runtime_identity_sha256') != identity['sha256']
                or type(snapshot.get('seed')) is not int or snapshot['seed'] != seed
                or snapshot.get('task_identity_sha256') != digest(task)
                or snapshot.get('model_identity_sha256') != result['model_identity_sha256']):
            raise HTTPException(502, '原生初态身份与任务、模型或运行代码不匹配')
        values = snapshot.get('values')
        if (not isinstance(values, list) or not 1 <= len(values) <= 4096
                or snapshot.get('state_count') != len(values)
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
            raise HTTPException(502, '原生完整积分初态缺失或无效')
        if (not isinstance(result['model_identity_sha256'], str) or len(result['model_identity_sha256']) != 64
                or any(c not in '0123456789abcdef' for c in result['model_identity_sha256'])):
            raise HTTPException(502, '原生模型身份无效')

    def _native(self, *, operation, task, scene, target, seed, snapshot=None, max_steps=None, render=False, name=None):
        report = {'id': 'ct-' + uuid4().hex, 'inspection_type': self.inspection_type,
                  'operation': operation, 'resource': reference(target), 'task': reference(task),
                  'scene': reference(scene), 'created_at': now(), 'status': 'running',
                  'purpose': 'configuration_trial', 'settings': {'seed_text': str(seed), 'max_steps': max_steps,
                                                                 'render': render}, 'result': None, 'error': None}
        if operation == 'trial': report['instance'] = reference(target)
        if self.owner_gate.directory_id:
            report['staging_directory_id'] = self.owner_gate.directory_id
        with self.repo.transaction():
            self._resolve(reference(target), target['kind'])
            self.repo.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)',
                                (report['id'], target['version_id'], report['created_at'], encoded(report).decode()))
            self.repo.pin('asset_inspection', report['id'], target['version_id'])
            if operation == 'trial': self.repo.pin('composed_task_trial', report['id'], target['version_id'])
        instance = None
        try:
            check = self._check(scene)
            report['static_check'] = check
            if check['status'] != 'passed': raise HTTPException(422, '组合输入文件检查未通过：' + str(check.get('error', '')))
            try:
                scratch, package = self._stage_inputs(report, scene)
                composition = SceneCompositionService._request(self, scene, package, 1, {'seed': seed})
                request = {'operation': operation, 'composition': composition, 'task': task, 'render': render}
                if operation == 'trial': request.update(snapshot=snapshot, max_steps=max_steps)
                if len(encoded(request)) > 8*1024**2: raise HTTPException(413, '组合任务worker请求超过8 MiB')
                result = self.runner(request, scratch)
                if (not isinstance(result, dict) or result.get('schema_version') != self.result_schema
                        or result.get('operation') != operation or 'error' in result):
                    raise HTTPException(502, '组合任务worker结果无效：' + str(result.get('error', '') if isinstance(result, dict) else '')[:1000])
                if len(encoded(result)) > MAX_RESULT: raise HTTPException(502, '组合任务worker结果超过2 MiB')
                if operation == 'sample':
                    for key in ('snapshot', 'initial_state', 'observation', 'runtime_identity', 'model_identity_sha256'):
                        if key not in result: raise HTTPException(502, '采样结果缺少：' + key)
                    InitialState.model_validate(result['initial_state'])
                    self._sample_evidence(result, task, seed)
                    native_snapshot = result['snapshot']
                    if not isinstance(native_snapshot, dict) or not native_snapshot:
                        raise HTTPException(502, '原生初态必须是非空对象')
                    with self.repo.transaction():
                        self._assert_execution()
                        self._compile(reference(task))
                        instance = self.resources._create({'kind': 'instance', 'name': name, 'data': {
                            'task': reference(task), 'seed': seed,
                            'sampling_method': 'seeded' if scene['data']['randomization'] else 'fixed',
                            'sampled_parameters': {'seed_text': str(seed), 'composition': result.get('composition', {})},
                            'initial_state': result['initial_state'],
                            'static_configuration': {'template_id': TEMPLATE_ID, 'scene': reference(scene),
                                'native_snapshot': native_snapshot, 'task_contract': result.get('task_contract', task['data'])}}})
                        self.repo.db.execute('INSERT INTO composed_task_instances VALUES(?,?,?)',
                            (instance['version_id'], instance['content_sha256'], digest(native_snapshot)))
                        report['instance'] = reference(instance)
                        # Keep the durable operation running until staging cleanup
                        # finishes. A crash here must still be recovered, and a
                        # concurrent deletion must not remove its cleanup ledger.
                        report['result'] = result
                        self.repo.db.execute('UPDATE asset_inspections SET document=? WHERE id=?',
                                            (encoded(report).decode(), report['id']))
                    report['status'] = 'completed'
                else:
                    if type(result.get('success')) is not bool or not isinstance(result.get('termination'), str):
                        raise HTTPException(502, '试运行结果缺少独立任务判据')
                    report.update(status='completed', result=result)
            finally:
                if 'staging' in report: self._cleanup_staging(report)
        except (HTTPException, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            report.update(status='failed', **inspection_error(exc, 1600))
        finally:
            report['finished_at'] = now()
            with self.repo.transaction():
                self._assert_execution(failed_report=report['status'] == 'failed')
                if report.get('staging_cleanup', {}).get('status') != 'retained':
                    self.repo.unpin('asset_inspection', report['id'])
                self.repo.db.execute('UPDATE asset_inspections SET document=? WHERE id=?',
                                    (encoded(report).decode(), report['id']))
        return report, instance

    def sample(self, *, task, seed, name):
        with self._execution('sample-' + uuid4().hex):
            with self.repo.lock: record, scene = self._compile(task)
            report, instance = self._native(operation='sample', task=record, scene=scene,
                target=record, seed=seed, name=name)
        if report['status'] != 'completed' or instance is None:
            raise HTTPException(422, {'message': report.get('error'), 'report_id': report['id']})
        result = report['result']
        return {'instance': instance, 'report_id': report['id'], 'native_validation': {
            'status': 'sampled', 'snapshot_sha256': digest(result['snapshot']), 'seed_text': str(seed),
            'runtime_identity': result['runtime_identity'], 'model_identity_sha256': result['model_identity_sha256'],
            'observation': result['observation'], 'staging_cleanup': report.get('staging_cleanup')}}

    def trial(self, *, instance, max_steps=None, render=False):
        with self._execution('trial-' + uuid4().hex):
            with self.repo.lock:
                record, task, scene, snapshot = self._instance(instance)
                steps = task['data']['max_steps'] if max_steps is None else max_steps
                if not 1 <= steps <= task['data']['max_steps']:
                    raise HTTPException(422, '试运行步数不得超过固定任务版本的max_steps')
            report, _ = self._native(operation='trial', task=task, scene=scene, target=record,
                seed=record['data']['seed'], snapshot=snapshot, max_steps=steps, render=render)
            return report

    def get_trial(self, trial_id):
        with self.repo.lock:
            row = self.repo.db.execute('SELECT document FROM asset_inspections WHERE id=?', (trial_id,)).fetchone()
        if row is None: raise HTTPException(404, '组合任务执行记录不存在')
        record = json.loads(row[0])
        if record.get('inspection_type') != self.inspection_type:
            raise HTTPException(404, '组合任务执行记录不存在')
        return record

    def trials(self, page, page_size):
        with self.repo.lock:
            condition = "json_extract(document,'$.inspection_type')=? AND json_extract(document,'$.operation')='trial'"
            total = self.repo.db.execute('SELECT COUNT(*) FROM asset_inspections WHERE '+condition, (self.inspection_type,)).fetchone()[0]
            offset = (page - 1) * page_size
            if offset >= total:
                return {'items': [], 'total': total, 'page': page, 'page_size': page_size}
            rows = self.repo.db.execute('SELECT document FROM asset_inspections WHERE '+condition+' ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?',
                (self.inspection_type, page_size, offset)).fetchall()
        fields = ('id', 'status', 'created_at', 'finished_at', 'resource', 'instance', 'task', 'purpose', 'error')
        items = []
        for row in rows:
            record = json.loads(row[0]); item = {key: record.get(key) for key in fields}
            item['success'] = (record.get('result') or {}).get('success'); items.append(item)
        return {'items': items, 'total': total, 'page': page, 'page_size': page_size}

    def delete_trial(self, trial_id):
        with self.repo.transaction():
            record = self.get_trial(trial_id)
            if (record['status'] == 'running' or ('staging' in record
                    and record.get('staging_cleanup', {}).get('status') != 'completed')):
                raise HTTPException(409, '运行中或暂存清理未完成的记录不能删除')
            self.repo.unpin('composed_task_trial', trial_id)
            self.repo.unpin('asset_inspection', trial_id)
            self.repo.db.execute('DELETE FROM asset_inspections WHERE id=?', (trial_id,))
        return {'deleted': True}
