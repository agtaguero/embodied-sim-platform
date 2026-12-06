"""Discover fixed task declarations and installed files without importing engines.

The catalog is a projection, not an import into the editable resource registry.
Asset pools are explicitly different from the objects selected by a native reset.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

from fastapi import HTTPException
from .model_xml import has_mujoco_root

ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = {
    'libero': ('LIBERO', 'MuJoCo'), 'robotwin': ('RoboTwin 2.0', 'SAPIEN'),
    'robocasa': ('RoboCasa365', 'MuJoCo'), 'maniskill': ('ManiSkill', 'SAPIEN'),
    'simpler': ('SimplerEnv', 'SAPIEN'), 'robodojo': ('RoboDojo', 'Isaac Sim'),
}
MODEL_FORMATS = {'.xml', '.urdf', '.glb', '.usdz', '.usd', '.usda', '.usdc'}
MESH_FORMATS = {'.obj', '.stl', '.ply', '.msh'}
VISUAL_FORMATS = MODEL_FORMATS | MESH_FORMATS
FILE_FORMATS = VISUAL_FORMATS | {'.png', '.jpg', '.jpeg', '.webp', '.mtl', '.bin', '.dae'}


def identifier(*parts):
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()[:32]


def read_json(path):
    return json.loads(path.read_text())


def site_package(python, package):
    paths = sorted((Path(python).parent.parent / 'lib').glob('python*/site-packages/' + package))
    return paths[0] if len(paths) == 1 else Path(python).parent.parent / 'missing-package' / package


@dataclass(frozen=True)
class AssetRoot:
    key: str
    label: str
    path: Path
    asset_type: str = 'collection'


def locations(benchmark, config, project=ROOT):
    runtime = config.get('runtimes', {}).get(benchmark, {})
    runtime = runtime if isinstance(runtime, dict) else {}
    execution = config.get(benchmark + '_execution', {})
    source = Path(execution.get('native_source') or runtime.get('source_path') or
                  project / '.runtimes/sources' / (benchmark + '-source'))
    python = Path(execution.get('native_python') or runtime.get('python') or
                  project / '.runtimes/envs' / benchmark / 'bin/python')
    if benchmark == 'libero':
        roots = [AssetRoot('objects', 'LIBERO 物体与场景', source / 'libero/libero/assets'),
                 AssetRoot('robots', 'robosuite 机器人', site_package(python, 'robosuite') / 'models/assets/robots', 'robot')]
    elif benchmark == 'robotwin':
        roots = [AssetRoot('objects', 'RoboTwin 物体', source / 'assets/objects', 'object'),
                 AssetRoot('robots', 'RoboTwin 机器人', source / 'assets/embodiments', 'robot')]
    elif benchmark == 'robocasa':
        roots = [AssetRoot('objects', '厨房物体', source / 'robocasa/models/assets/objects', 'object'),
                 AssetRoot('fixtures', '厨房家具与器具', source / 'robocasa/models/assets/fixtures', 'furniture'),
                 AssetRoot('scenes', '厨房场景', source / 'robocasa/models/assets/scenes', 'environment'),
                 AssetRoot('robots', 'RoboCasa 机器人', project / '.runtimes/sources/robocasa-robosuite-source/robosuite/models/assets/robots', 'robot')]
    elif benchmark == 'maniskill':
        roots = [AssetRoot('package', 'ManiSkill 内置模型', site_package(python, 'mani_skill') / 'assets'),
                 AssetRoot('downloads', 'ManiSkill 安装资产', Path(os.environ.get('MS_ASSET_DIR', str(project / '.runtimes/assets/maniskill'))))]
    elif benchmark == 'simpler':
        native = source / 'ManiSkill2_real2sim'
        roots = [AssetRoot('robots', 'SimplerEnv 机器人', native / 'mani_skill2_real2sim/assets', 'robot'),
                 AssetRoot('objects', 'SimplerEnv 场景与物体', native / 'data', 'object')]
    else:
        roots = [AssetRoot('objects', 'RoboDojo 物体', source / 'Assets/Object', 'object'),
                 AssetRoot('robots', 'RoboDojo 机器人', source / 'Assets/Robots', 'robot'),
                 AssetRoot('scenes', 'RoboDojo 房间', source / 'Assets/Room', 'environment')]
    # An installation may explicitly mount a package through a symlink. Bind
    # that root once; child symlinks are never followed by the catalog or reader.
    return source, [AssetRoot(r.key, r.label, r.path.resolve(), r.asset_type) for r in roots]


SCENE_YAML_BYTES = 256 * 1024
KITCHEN_SCENE = re.compile(r'kitchen_(layouts|styles)/(train|test)/[a-zA-Z0-9_.-]+\.yaml')


def inventory(root, *, scenes=None):
    paths, models, visited = [], [], 0
    if not root.path.is_dir():
        return [], 'missing', '安装目录不存在'
    started = time.monotonic()
    for directory, dirs, files, directory_fd in os.fwalk(root.path, follow_symlinks=False):
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and
                         not (Path(directory) / name).is_symlink())
        for name in sorted(files):
            visited += 1
            if visited > 250000 or time.monotonic() - started > 20:
                raise ValueError('资产目录超过扫描预算（250000 文件 / 20 秒）')
            path = Path(directory) / name
            suffix = path.suffix.lower()
            if suffix not in VISUAL_FORMATS and not (scenes is not None and suffix == '.yaml'):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(root.path).as_posix()
            if suffix == '.yaml':
                if match := KITCHEN_SCENE.fullmatch(relative):
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                    with os.fdopen(fd, 'rb') as stream:
                        if not stat.S_ISREG(os.fstat(fd).st_mode):
                            continue
                        raw = stream.read(SCENE_YAML_BYTES + 1)
                    if len(raw) > SCENE_YAML_BYTES:
                        scenes[relative] = {'preview_unavailable': '厨房场景配置超过 256 KiB'}
                        continue
                    try:
                        definition = raw.decode('utf-8')
                    except UnicodeDecodeError:
                        scenes[relative] = {'preview_unavailable': '厨房场景配置不是 UTF-8'}
                        continue
                    scenes[relative] = {'kind': 'layout' if match[1] == 'layouts' else 'style', 'split': match[2],
                                        'sha256': hashlib.sha256(raw).hexdigest(), 'yaml': definition}
                continue
            if suffix == '.xml':
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                with os.fdopen(fd, 'rb') as stream:
                    if not stat.S_ISREG(os.fstat(fd).st_mode) or not has_mujoco_root(stream):
                        continue
            paths.append(relative)
            if suffix in MODEL_FORMATS:
                models.append(relative)
    # A model is the browseable entry; its component meshes remain dependencies.
    covered = {str(Path(path).parent) for path in models if str(Path(path).parent) != '.'}
    meshes = []
    for path in paths:
        if Path(path).suffix.lower() not in MESH_FORMATS:
            continue
        if any(str(parent) in covered for parent in Path(path).parents):
            continue
        # Prefer the visual mesh when a package also contains decomposed hulls.
        if any(word in path.lower() for word in ('collision', 'coacd', 'convex')):
            continue
        meshes.append(path)
    entries = sorted(set(models + meshes) | set(scenes or {}))
    if scenes:
        return entries, 'installed', '已读取官方厨房布局与样式定义'
    return entries, 'installed' if entries else 'empty', ('已发现实际模型文件；执行资格另行检查' if entries else '目录存在，尚未发现支持的模型文件')


def kitchen_declarations(source):
    """Read literal category references and inheritance, without importing tasks."""
    classes = {}
    directory = source / 'robocasa/environments/kitchen'
    for path in sorted(directory.rglob('*.py')):
        if path.is_symlink() or path.stat().st_size > 2 * 1024**2:
            continue
        try:
            raw = path.read_bytes()
            tree = ast.parse(raw)
        except (OSError, ValueError, SyntaxError):
            continue
        evidence = {'path': path.relative_to(source).as_posix(), 'sha256': hashlib.sha256(raw).hexdigest(), 'pinned': False}
        for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            tokens = set()
            for node in ast.walk(cls):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'FixtureType':
                    tokens.add(node.attr.lower())
                values = []
                if isinstance(node, ast.keyword) and node.arg == 'obj_groups':
                    values.append(node.value)
                if isinstance(node, ast.Dict):
                    values.extend(value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant) and key.value == 'obj_groups')
                for value in values:
                    # Expressions and RNG decisions remain native-only.
                    literals = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
                    tokens.update(v.value for v in literals if isinstance(v, ast.Constant) and isinstance(v.value, str))
            classes[cls.name] = (tokens, [base.id for base in cls.bases if isinstance(base, ast.Name)], evidence)
    return classes


def kitchen_dependencies(name, classes, seen=None):
    seen = set() if seen is None else seen
    if name not in classes or name in seen or name == 'Kitchen':
        return set(), []
    seen.add(name)
    own, bases, evidence = classes[name]
    tokens, sources = set(own), [evidence]
    for base in bases:
        inherited, files = kitchen_dependencies(base, classes, seen)
        tokens.update(inherited)
        sources.extend(file for file in files if file not in sources)
    return tokens, sources


def tokens_for_task(benchmark, task, source):
    """Return explicit source declarations, never guess objects from task names."""
    tokens, evidence, errors = set(), [], []
    if benchmark == 'libero':
        path = source / 'libero/libero' / task['bddl_file']
        expected = task.get('bddl_sha256')
    elif benchmark == 'robotwin':
        path, expected = source / task['source_file'], None
    elif benchmark == 'robodojo':
        path, expected = source / task['config_path'], task.get('config_sha256')
    else:
        path = None
    if path is not None:
        try:
            if path.is_symlink() or path.stat().st_size > 2 * 1024**2:
                raise ValueError('任务声明文件超限或为符号链接')
            raw = path.read_bytes()
            actual = hashlib.sha256(raw).hexdigest()
            if expected and actual != expected:
                raise ValueError('任务声明文件与固定清单摘要不符')
            text = raw.decode()
            evidence.append({'path': path.relative_to(source).as_posix(), 'sha256': actual,
                             'pinned': bool(expected)})
            if benchmark == 'libero':
                for section in ('fixtures', 'objects'):
                    match = re.search(r'\(:' + section + r'\s+(.*?)\)', text, re.S)
                    if match:
                        tokens.update(re.findall(r'-\s+([A-Za-z0-9_]+)', match[1]))
            elif benchmark == 'robotwin':
                for node in ast.walk(ast.parse(text)):
                    if isinstance(node, ast.keyword) and node.arg == 'modelname' and isinstance(node.value, ast.Constant):
                        if isinstance(node.value.value, str):
                            tokens.add(node.value.value)
            else:
                # Fixed configuration category names identify candidate pools;
                # the actual model index is chosen by the native reset.
                tokens.update(re.findall(r'^\s+name:\s*[\"\']?([A-Za-z0-9_-]+)', text, re.M))
        except OSError as exc:
            errors.append(f"{path.relative_to(source)}: {exc.strerror or type(exc).__name__}"[:300])
        except (ValueError, SyntaxError, UnicodeError) as exc:
            errors.append(str(exc)[:300])
    if benchmark == 'maniskill':
        for row in task.get('task_assets', []):
            tokens.add(row['path'].rstrip('/'))
        robots = task.get('default_robot', [])
        tokens.update([robots] if isinstance(robots, str) else robots)
    if benchmark == 'libero':
        tokens.add('panda')
    if benchmark == 'robotwin':
        tokens.add('aloha-agilex')
    if benchmark == 'robodojo':
        tokens.add('x5')
    if benchmark == 'simpler':
        suite = task.get('suite', '')
        if 'google' in suite:
            tokens.add('googlerobot_description')
        elif 'widowx' in suite:
            tokens.add('widowx_description')
    if benchmark == 'robocasa':
        tokens.add('panda')
    return sorted(tokens), evidence, errors


def build_catalog(benchmark, config, project=ROOT):
    if benchmark not in BENCHMARKS:
        raise HTTPException(404, 'Benchmark 不存在')
    manifest_path = project / 'config/runtime-specs' / benchmark / 'tasks.json'
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    version = hashlib.sha256(raw).hexdigest()
    source, roots = locations(benchmark, config, project)
    upstream = manifest.get('source') or read_json(project / 'config/runtime-specs/robodojo/source.json')
    assets, root_states = [], []
    for root in roots:
        scenes = {} if benchmark == 'robocasa' and root.key == 'scenes' else None
        try:
            paths, status, reason = inventory(root, scenes=scenes)
        except (OSError, ValueError) as exc:
            paths, status, reason = [], 'error', ((exc.strerror or type(exc).__name__) if isinstance(exc, OSError) else str(exc))[:300]
        collection_id = identifier(benchmark, root.key)
        root_states.append({'id': collection_id, 'key': root.key, 'name': root.label,
                            'status': status, 'reason': reason, 'asset_count': len(paths)})
        for path in paths:
            entry = Path(path)
            name = entry.parent.as_posix() if entry.stem.lower() in {'model', 'object', 'textured', 'mobility'} else path
            assets.append({'id': identifier(benchmark, root.key, path), 'kind': 'asset', 'benchmark': benchmark,
                           **((scenes[path] if 'preview_unavailable' in scenes[path] else {'scene_definition': scenes[path]})
                              if scenes and path in scenes else {}),
                           'name': name, 'path': path, 'root': root.key, 'collection_id': collection_id,
                           'asset_type': ('robot' if 'robots' in entry.parts else root.asset_type),
                           'format': entry.suffix[1:].lower(), 'read_only': True})
    asset_index = {}
    for asset in assets:
        path = asset['path'].lower().replace('-', '_')
        parts = path.split('/')
        keys = set(parts) | {Path(path).stem}
        keys.update('/'.join(parts[:i]) for i in range(1, len(parts) + 1))
        for key in keys:
            asset_index.setdefault(key, set()).add(asset['id'])
    tasks = []
    kitchen = kitchen_declarations(source) if benchmark == 'robocasa' else {}
    for item in manifest['tasks']:
        native_id = item.get('id') or item['configuration_id']
        tokens, evidence, warnings = tokens_for_task(benchmark, item, source)
        if benchmark == 'robocasa':
            categories, sources = kitchen_dependencies(native_id, kitchen)
            tokens = sorted(set(tokens) | categories)
            evidence.extend(sources)
            if not sources:
                warnings.append('未找到当前安装中的任务类声明；候选资产由原生场景确认')
        dependency_ids = sorted(set().union(*(asset_index.get(token.lower().replace('-', '_'), set()) for token in tokens)))
        tasks.append({'id': identifier(benchmark, 'task', native_id), 'kind': 'task', 'benchmark': benchmark,
                      'name': item.get('name') or native_id, 'native_id': native_id,
                      'suite': item.get('suite') or item.get('groups', {}).get('dimension', ''),
                      'description': item.get('description', ''), 'read_only': True,
                      'manifest_sha256': version, 'definition': item,
                      'dependencies': dependency_ids, 'dependency_tokens': tokens,
                      'collections': [r['id'] for r in root_states], 'evidence': evidence, 'warnings': warnings})
    return {'benchmark': benchmark, 'name': BENCHMARKS[benchmark][0], 'engine': BENCHMARKS[benchmark][1],
            'source': upstream, 'manifest_sha256': version, 'roots': roots, 'collections': root_states,
            'assets': assets, 'tasks': tasks, 'built_at': time.time()}
