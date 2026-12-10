"""Resolve complete scene inputs through the existing bounded native lifecycle."""
import hashlib
from pathlib import Path

from fastapi import HTTPException

from ..asset_inspection.service import AssetInspectionService, encoded
from ..resources.service import reference

MAX_NODES = 64
MAX_FILES = 1024
MAX_BYTES = 1024**3
MAX_REQUEST = 8 * 1024**2


class SceneCompositionService(AssetInspectionService):
    inspection_type = 'scene'
    result_schema = 'scene-native-composition.v1'
    worker_module = 'local_platform.scene_composition.worker'
    directory_name = 'scene-compositions'
    directory_env = 'SIM_PLATFORM_SCENE_WORK_DIR'
    python_env = 'SIM_PLATFORM_SCENE_PYTHON'

    def __init__(self, files, data_dir, *, runner=None, capacity=None):
        self.checker_sha256 = self._checker_identity()
        super().__init__(files, data_dir, runner=runner, capacity=capacity)

    @staticmethod
    def _checker_identity():
        from ..asset_inspection import service as lifecycle
        from ..resources import models
        return hashlib.sha256(encoded({str(path.relative_to(Path(__file__).resolve().parents[2])): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (Path(__file__), Path(lifecycle.__file__), Path(models.__file__))})).hexdigest()

    def _record(self, resource_id, version_id):
        record = self.resources.get(resource_id, version_id)
        if record['kind'] != 'scene': raise HTTPException(422, '组合入口需要场景的固定版本')
        return record

    def _format(self, record):
        return 'mujoco_scene'

    def _resolve(self, ref, kind):
        record = self.resources.get(ref['resource_id'], ref['version_id'])
        if record['kind'] != kind or reference(record) != ref:
            raise HTTPException(409, '场景引用的资源身份不匹配')
        return record

    def _components(self, record):
        nodes = record['data']['objects']
        if len(nodes) > MAX_NODES: raise HTTPException(413, '本地原生组合最多64个场景节点')
        result = []
        for node in nodes:
            try:
                asset = self._resolve(node['asset'], 'asset')
                adaptation = self._resolve(node['adaptation'], 'adaptation') if node['adaptation'] else None
                if adaptation:
                    data = adaptation['data']
                    if data['asset'] != node['asset']: raise HTTPException(422, '节点适配版本不属于所选资产版本：' + node['node_id'])
                    if data['engine'] != 'mujoco': raise HTTPException(422, '场景组合仅支持MuJoCo适配：' + node['node_id'])
                    if Path(data['entrypoint'] or '').suffix.lower() not in {'.xml', '.urdf'}:
                        raise HTTPException(422, 'MuJoCo适配需要XML或URDF入口：' + node['node_id'])
                    source = adaptation
                else:
                    data = asset['data']
                    if data['units'] != 'm' or data['coordinate_frame'] != 'right_handed_z_up':
                        raise HTTPException(422, '场景资产需要米和右手Z向上坐标，或明确的MuJoCo适配：' + node['node_id'])
                    if data['format'] not in {'mjcf', 'urdf', 'primitive'}:
                        raise HTTPException(422, '此资产尚无MuJoCo组合适配：' + node['node_id'])
                    if data['format'] == 'primitive' and data['files']:
                        raise HTTPException(422, 'primitive不能携带未消费的文件，请使用明确的原生格式')
                    source = asset
                if source['data'].get('format') != 'primitive' and not source['data']['entrypoint']:
                    raise HTTPException(422, '场景资产缺少实际原生入口：' + node['node_id'])
            except HTTPException as exc:
                raise HTTPException(exc.status_code, {'message': str(exc.detail), 'node_ids': [node['node_id']]}) from exc
            result.append({'node_id': node['node_id'], 'asset': asset, 'adaptation': adaptation, 'source': source})
        return result

    @staticmethod
    def _prefix(source):
        return source['resource_id'] + '/' + source['version_id'] + '/'

    def _input_files(self, record):
        files = {}
        for node in self._components(record):
            source = node['source']
            for item in source['data']['files']:
                path = self._prefix(source) + item['path']
                files[path] = {**item, 'path': path}
        return list(files.values())

    def _check_limits(self, record):
        files = self._input_files(record)
        if len(files) > MAX_FILES or sum(item['size_bytes'] for item in files) > MAX_BYTES:
            raise HTTPException(413, '场景原生输入超过1024文件或1 GiB上限')
        for node in self._components(record):
            try:
                self.files.check_limits(node['source'])
            except HTTPException as exc:
                raise HTTPException(exc.status_code, {'message': str(exc.detail), 'node_ids': [node['node_id']]}) from exc

    def _check(self, record):
        if self._checker_identity() != self.checker_sha256:
            raise HTTPException(409, '场景输入检查代码已变化，请重启服务后重新检查')
        components, checked = [], {}
        for node in self._components(record):
            source = node['source']; key = source['version_id']
            if source['data'].get('format') == 'primitive':
                check = {'status': 'passed', 'scope': 'primitive_declaration; native shape validation remains pending'}
            else:
                if key not in checked: checked[key] = self.files.check(source['resource_id'], key)
                child = checked[key]
                check = {name: child.get(name) for name in ('id', 'status', 'checker_sha256', 'error')}
            components.append({'node_id': node['node_id'], 'source': reference(source), **check})
        return {'id': 'scene-check-' + hashlib.sha256(encoded(components)).hexdigest(),
                'status': 'passed' if all(item['status'] == 'passed' for item in components) else 'failed',
                'checker_sha256': self.checker_sha256, 'components': components,
                'error': '; '.join(str(item.get('error') or item['status']) for item in components if item['status'] != 'passed')[:1000]}

    def _request(self, record, package, steps, settings):
        settings = settings or {'seed': 0}
        if set(settings) != {'seed'} or type(settings['seed']) is not int or not 0 <= settings['seed'] <= 2**63 - 1:
            raise HTTPException(422, '场景预览只接受非负63位整数seed')
        nodes = []
        for item in self._components(record):
            source = item.pop('source'); entrypoint = source['data']['entrypoint']
            nodes.append({**item, 'entrypoint': str(package / (self._prefix(source) + entrypoint)) if entrypoint else None})
        request = {'scene': record['data'], 'nodes': nodes, 'steps': steps, 'seed': settings['seed'], 'package_root': str(package)}
        if len(encoded(request)) > MAX_REQUEST: raise HTTPException(413, '场景worker输入清单超过8 MiB上限')
        return request

    def _report_settings(self, settings):
        seed = (settings or {}).get('seed', 0)
        return {'seed': seed, 'seed_text': str(seed)}

    def capabilities(self):
        return {'schema_version': 'scene-composition-capabilities.v1', 'engine': 'mujoco',
            'asset_formats': ['mjcf', 'urdf', 'primitive'], 'native_scene_preview': True,
            'task_qualification': False, 'coordinate_frame': 'right_handed_z_up', 'units': 'm',
            'physics_fields': ['engine', 'gravity_m_s2', 'timestep_seconds', 'friction'],
            'node_parameters': ['mass_kg', 'friction', 'joint_positions'], 'randomization_parameters': ['position.x', 'position.y', 'position.z', 'yaw'],
            'limits': {'nodes': MAX_NODES, 'files': MAX_FILES, 'input_bytes': MAX_BYTES, 'request_bytes': MAX_REQUEST,
                       'steps': 100, 'geometry_bytes': 16 * 1024**2},
            'limitations': ['组合模型必须重新原生编译；单资产通过不代表场景或任务通过',
                '约束按节点位置关系检查，不替代网格碰撞；实际接触单独报告',
                '相机/灯光和全局物理由场景配置统一管理，子模型全局选项覆盖会报告',
                '场景预览与任务控制器、判据及实例执行资格分开']}
