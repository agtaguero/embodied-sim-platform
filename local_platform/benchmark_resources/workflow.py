"""Snapshot official bytes into the immutable resource graph; reuse native tasks."""
from copy import deepcopy
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path

from fastapi import HTTPException

from ..resources.models import ResourceContent
from ..resources.service import content, digest, reference
from ..resource_execution.template import ASSETS, CAMERAS, LIGHTS
from ..composed_tasks.contract import default_task_data, validate_task
from .files import snapshot_files, visual_bundle
from .component_source import asset_version
from .rigid import CONVERSION, rigid_object

PANDA_REVISION = 'b0655057a9df2abe39ea7fc989914ba6f248301c'


def declarations(blobs):
    return [{'path': path, 'size_bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
            for path, raw in sorted(blobs.items())]


def matches_historical_snapshot(manifest, requested):
    if digest(manifest) == requested:
        return True
    if 'asset_upstream_version' in manifest:
        prior = {k: v for k, v in manifest.items() if k != 'asset_upstream_version'}
        if digest(prior) == requested:
            del manifest['asset_upstream_version']
            return True
    return False


class BenchmarkWorkflow:
    def __init__(self, browser, files, tasks):
        self.browser, self.files, self.tasks = browser, files, tasks
        self.resources = files.resources
        self.panda_root = Path(os.environ.get('SIM_PLATFORM_COMPOSED_PANDA_ASSETS',
            browser.project / '.cache/downloads' / ('mujoco-menagerie-' + PANDA_REVISION[:12]) / 'franka_emika_panda')).resolve()

    def _prepare(self, benchmark, identifier, *, obj_materials=None):
        catalog, item = self.browser.model(benchmark, identifier)
        if reason := item.get('reference_unavailable'):
            raise HTTPException(422, reason)
        blobs = {}
        if self.browser.published is not None:
            package = self.browser.published.package(catalog, identifier)
            if obj_materials:
                package = package.get('display_materials', package)
            bundle = self.browser.published.bundle(catalog, package['bundle'], '', blobs)
            version = package['asset_upstream_version']
        else:
            root = next(root for root in catalog['roots'] if root.key == item['root'])
            bundle = visual_bundle(root.path, item, '', contents=blobs, obj_materials=obj_materials)
            version = asset_version(self.browser.project, benchmark, root, catalog['source'], snapshot_files(bundle), blobs)
        manifest = {'benchmark': benchmark, 'asset_id': identifier, 'source': catalog['source'],
                    'entrypoint': bundle['entrypoint'], 'format': item['format'], 'asset_type': item['asset_type'],
                    'files': snapshot_files(bundle), 'conversion': CONVERSION}
        if version is not None:
            manifest['asset_upstream_version'] = version
        converted, height, reason = None, .08, '当前场景执行器只支持 MuJoCo MJCF / URDF；此格式可保存引用并继续预览'
        compatible = item['format'] in {'xml', 'urdf'}
        if compatible:
            reason = '可加入 MuJoCo 场景；是否能执行由原生检查决定。机器人控制器和关节物体需单独配置'
        if item['format'] == 'xml' and item['asset_type'] in {'object', 'collection'}:
            try:
                converted, height = rigid_object(blobs[bundle['entrypoint']])
                reason = '可创建 Panda 推物任务：保留原始网格、纹理和碰撞几何，移除无变换容器并添加自由关节；仍需原生采样验证'
            except ValueError as exc:
                reason = str(exc)
        manifest['converted_sha256'] = hashlib.sha256(converted).hexdigest() if converted is not None else None
        manifest['placement_height_m'] = height
        return item, manifest, blobs, converted, height, reason, compatible

    def plan(self, benchmark, identifier):
        item, manifest, _, converted, height, reason, compatible = self._prepare(benchmark, identifier)
        return {'snapshot_sha256': digest(manifest), 'files': manifest['files'],
                'total_bytes': sum(f['size_bytes'] for f in manifest['files']),
                'format': item['format'], 'can_add_to_scene': compatible, 'can_create_task': converted is not None,
                'robot_available': self._robot_available(benchmark),
                'placement_height_m': height, 'reason': reason, 'native_checked': False,
                'conversion': CONVERSION if converted is not None else None}

    def _save(self, value, *, require_existing=False):
        value = ResourceContent.model_validate(value).model_dump(mode='json')
        sha = digest(value)
        identifier = 'res_benchmark_' + sha
        versions = self.resources.repository.versions(identifier)
        if versions:
            existing = next((row for row in versions if content(row) == value), None)
            if existing is not None:
                return self.resources.get(identifier, existing['version_id'])
            retired = self.resources.repository.deleted_content(identifier, sha)
            if require_existing or retired is None or content(retired) != value:
                raise HTTPException(409, '固定引用身份冲突')
        if require_existing:
            raise HTTPException(409, '历史引用尚未登记，请重新检查当前资产来源')
        return self.resources._create(value, identifier)

    @contextmanager
    def _publication(self, blobs):
        with self.files.gc.temporary_directory('.benchmark-reference-') as directory:
            unique = {hashlib.sha256(raw).hexdigest(): raw for raw in blobs}
            for sha, raw in unique.items():
                path = Path(directory) / sha
                with path.open('xb') as temporary:
                    temporary.write(raw)
                    temporary.flush()
                    os.fsync(temporary.fileno())
            publish = self.files.prepare_publication(Path(directory), [{'sha256': sha, 'size_bytes': len(raw)}
                                                                       for sha, raw in unique.items()])
            with self.resources.repository.transaction():
                publish()
                yield

    def _robot_available(self, benchmark):
        if self.browser.published is not None:
            return self.browser.catalog(benchmark)['panda'] is not None
        return (self.panda_root / 'panda.xml').is_file()

    def _robot(self, benchmark):
        item = {'path': 'panda.xml', 'format': 'mjcf'}
        # MuJoCo obtains materials from MJCF and ignores OBJ mtllib comments.
        blobs = {}
        if self.browser.published is not None:
            catalog = self.browser.catalog(benchmark)
            bundle = self.browser.published.bundle(catalog, catalog['panda'], '', blobs)
        else:
            bundle = visual_bundle(self.panda_root, item, '', obj_materials=False, contents=blobs)
        files = snapshot_files(bundle)
        return {'kind': 'asset', 'name': 'MuJoCo Menagerie · Panda',
            'description': '完整文件机器人；本次读取的依赖字节由 SHA-256 固定，原生采样检查实际控制绑定。',
            'tags': ['composition-robot'],
            'source': {'origin': 'official', 'uri': 'https://github.com/google-deepmind/mujoco_menagerie',
                       'upstream_version': 'installed-snapshot:' + digest(files), 'license': 'Apache-2.0'},
            'data': {'asset_type': 'robot', 'format': 'mjcf', 'entrypoint': 'panda.xml', 'files': files}}, blobs

    def create(self, benchmark, identifier, snapshot_sha256, create_task=False, name=None):
        item, manifest, blobs, converted, height, reason, compatible = self._prepare(benchmark, identifier)
        legacy = digest(manifest) != snapshot_sha256
        if legacy and not matches_historical_snapshot(manifest, snapshot_sha256):
            stale = HTTPException(409, '官方资产、依赖或适配规则已变化，请重新检查引用')
            if not compatible or not any(path.lower().endswith('.obj') for path in blobs):
                raise stale
            # Replay an already registered material-rich reference only when
            # all of its original bytes and its stored resource still match.
            try:
                item, manifest, blobs, converted, height, reason, compatible = self._prepare(
                    benchmark, identifier, obj_materials=True)
            except (OSError, ValueError) as exc:
                raise stale from exc
            if not matches_historical_snapshot(manifest, snapshot_sha256):
                raise stale
        if create_task and converted is None:
            raise HTTPException(422, reason)
        if create_task and not self._robot_available(benchmark):
            raise HTTPException(422, '推物模板缺少完整 Panda 模型，请运行环境安装的 fixtures 步骤或配置 SIM_PLATFORM_COMPOSED_PANDA_ASSETS')
        source = manifest['source']
        value = {'kind': 'asset', 'name': f"{benchmark} · {item['name']}"[:200],
            'description': 'Benchmark 官方资产的不可变文件快照；引用不修改官方安装，执行能力由原生检查确定。',
            'tags': ['benchmark-reference', benchmark],
            'source': {'origin': 'official', 'uri': f"benchmark://{benchmark}/assets/{identifier}",
                       'upstream_version': manifest.get('asset_upstream_version') or str(source.get('revision', source.get('version', 'installed')))[:240],
                       'license': str(source['license'])[:500] if source.get('license') else None},
            'data': {'asset_type': item['asset_type'] if item['asset_type'] in {'robot', 'gripper', 'object', 'furniture', 'environment', 'material'} else 'object',
                     'format': 'mjcf' if item['format'] == 'xml' else item['format'] if item['format'] in {'urdf', 'glb'} else 'other',
                     'entrypoint': manifest['entrypoint'], 'files': manifest['files'],
                     'declared_properties': {'benchmark_reference': manifest}}}
        # Hold the existing byte-GC lease through publication and metadata commit.
        # Failed publication rolls back the entire graph; orphan CAS bytes remain
        # eligible for the existing GC, never partially registered resources.
        robot_value, robot_blobs = self._robot(benchmark) if create_task else (None, {})
        all_blobs = [*blobs.values(), *robot_blobs.values(), *([converted] if converted is not None else [])]
        with self._publication(all_blobs):
            original = self._save(value, require_existing=legacy)
            asset = original
            if converted is not None:
                derived = deepcopy(value)
                derived.update(name=(value['name'] + ' · 可组合刚体')[:200], derived_from=reference(original))
                derived['source']['origin'] = 'custom'
                derived['description'] = reason
                derived['data']['declared_properties']['conversion'] = CONVERSION
                converted_blobs = {**blobs, manifest['entrypoint']: converted}
                derived['data']['files'] = declarations(converted_blobs)
                asset = self._save(derived, require_existing=legacy)
            result = {'original': original, 'asset': asset, 'snapshot_sha256': snapshot_sha256,
                      'can_add_to_scene': compatible, 'native_checked': False, 'reason': reason,
                      'placement_height_m': height}
            if create_task:
                robot = self._save(robot_value)
                supports = {key: self._save({'kind': 'asset', 'name': '组合场景 · ' + key, 'data': ASSETS[key]})
                            for key in ('goal', 'floor')}
                label = name or f"{item['name']} · Panda 推物"
                scene = self.resources._create({'kind': 'scene', 'name': (label + ' · 场景')[:200],
                    'description': '引用 Benchmark 固定资产及完整 Panda 模型的自建场景，可编辑布局后重新生成任务。',
                    'tags': ['benchmark-composed', benchmark], 'data': {
                        'objects': [{'node_id': key, 'asset': reference(record), 'position': position, 'roles': [key],
                                     'parameters': {'mass_kg': .08} if key == 'object' else {}}
                                    for key, record, position in [('robot', robot, [0., 0., 0.]),
                                        ('object', asset, [.4, 0., height + .001]),
                                        ('goal', supports['goal'], [.56, 0., height]),
                                        ('floor', supports['floor'], [0., 0., 0.])]],
                        'cameras': CAMERAS, 'lights': LIGHTS,
                        'physics': {'engine': 'mujoco', 'gravity_m_s2': [0., 0., -9.81], 'timestep_seconds': .002, 'friction': .55}}})
                task_data = default_task_data(reference(scene), 'robot', 'object', 'goal')
                task_data['initialization']['mode'] = 'fixed'
                validate_task(task_data, scene['data'])
                self.tasks._check_limits(scene)
                task = self.resources._create({'kind': 'task', 'name': label, 'data': task_data})
                result.update(scene=scene, task=task)
            return result
