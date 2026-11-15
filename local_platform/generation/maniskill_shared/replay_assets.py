"""Shared frozen replay assets with explicit per-provider dependency contracts."""
import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..source_replay import _cached_hash, file_hash
from ..source_replay_assets import validate_asset_references
from ..source_replay_maniskill_layouts import robot_asset_identity as registry_robot_identity

TREES = {'table': 'utils/scene_builder/table/assets', 'ground': 'utils/building/assets'}


def file_identity(path, root, fresh):
    path, root = Path(path).absolute(), Path(root).absolute()
    if (not path.is_relative_to(root) or path.resolve() != path
            or any(parent.is_symlink() for parent in [path, *path.parents]) or not path.is_file()):
        raise ValueError('Replay runtime file is missing, linked or outside its root')
    before = path.stat()
    stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    sha = file_hash(path) if fresh else _cached_hash(str(path), stamp)
    after = path.stat()
    if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('Replay runtime file changed during verification')
    return {'path': str(path), 'sha256': sha, 'size_bytes': before.st_size}


def tree_identity(directory, *, fresh=False, skip_bytecode=True):
    if directory.is_symlink() or directory.resolve() != directory or not directory.is_dir():
        raise ValueError('Replay asset/module directory is missing or linked')
    files = {}
    for path in sorted(directory.rglob('*')):
        if skip_bytecode and ('__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}):
            continue
        if path.is_symlink():
            raise ValueError('Replay asset/module tree contains a symbolic link')
        if path.is_file():
            identity = file_identity(path, directory, fresh)
            files[path.relative_to(directory).as_posix()] = {k: v for k, v in identity.items() if k != 'path'}
    if not files:
        raise ValueError('Replay asset/module tree is empty')
    return files


def robot_asset_identity(package, binding, *, fresh=False):
    robot = binding['robot_id']
    stick = robot == 'panda_stick'
    root = package / 'assets/robots/panda'
    files = tree_identity(root, fresh=fresh)
    urdf = root / ('panda_stick.urdf' if stick else 'panda_v2.urdf')
    file_identity(urdf, root, fresh)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('Replay Panda URDF exceeds parsing budget')
    try:
        model = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('Replay Panda URDF is invalid') from exc
    if binding['assets']['strict_robot_joints']:
        joints = [(node.get('name'), node.get('type')) for node in model.iter('joint') if node.get('type') != 'fixed']
        expected = [(f'panda_joint{i}', 'revolute') for i in range(1, 8)]
        if not stick:
            expected += [('panda_finger_joint1', 'prismatic'), ('panda_finger_joint2', 'prismatic')]
        if joints != expected:
            raise ValueError('Replay requires the official Panda arm/finger joints')
        tcp = model.find("./joint[@name='panda_hand_tcp_joint']")
        if (tcp is None or tcp.get('type') != 'fixed'
                or tcp.find('parent') is None or tcp.find('parent').get('link') != 'panda_hand'
                or tcp.find('child') is None or tcp.find('child').get('link') != 'panda_hand_tcp'
                or tcp.find('origin') is None
                or tcp.find('origin').get('xyz', '').split() != ['0', '0', '0.15' if stick else '0.1034']
                or tcp.find('origin').get('rpy', '').split() != ['0', '0', '0']):
            raise ValueError('Replay requires the official ' + ('PandaStick' if stick else 'Panda') + ' TCP offset')
    resources = []
    for node in model.iter():
        relative = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if relative:
            if any(c in relative for c in (':', '\\', '%', '?', '#')) or Path(relative).is_absolute():
                raise ValueError('Replay Panda resource URI is invalid')
            path = root / relative
            file_identity(path, root, fresh)
            resources.append(path)
    validate_asset_references(resources, root)
    return {'robot_uid': robot, 'urdf_path': str(urdf), 'trees': {str(root): files}}


def dependency_identity(site, runtime_root, *, dependencies, metadata, fresh=False):
    """A runtime root selects the NumPy overlay; IK-only contracts use their native site."""
    overlay = (Path(runtime_root) / '.runtimes/envs/generation-maniskill/lib' / site.parent.name / 'site-packages'
               if runtime_root is not None else None)
    sites = {name: overlay if name == 'numpy' and overlay is not None else site for name in (*dependencies, *metadata)}
    distributions = {}
    for directory in set(sites.values()):
        for dist in importlib.metadata.distributions(path=[str(directory)]):
            name = dist.metadata.get('Name', '').lower().replace('_', '-')
            if name in sites and sites[name] == directory:
                if name in distributions:
                    raise ValueError('Replay has duplicate runtime dependency metadata')
                distributions[name] = dist
    result = {}
    for name, directory in sites.items():
        if name not in distributions:
            raise ValueError('Replay runtime dependency is missing: ' + name)
        dist = distributions[name]
        if name == 'numpy' and overlay is not None and dist.version != '1.26.4':
            raise ValueError('Replay requires the generation NumPy 1.26.4 overlay')
        paths = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
        if len(paths) != 1:
            raise ValueError('Replay runtime metadata path is ambiguous: ' + name)
        item = {'version': dist.version, 'metadata': file_identity(Path(dist.locate_file(paths[0])).absolute(), directory, fresh)}
        if overlay is not None or name in dependencies:
            module = directory / (dependencies[name] if name in dependencies else metadata[name])
            item['module_root'] = str(module)
            if overlay is not None:
                item['entrypoint'] = file_identity(module / '__init__.py', directory, fresh)
            if name in dependencies:
                item['files'] = tree_identity(module, fresh=fresh)
        result[name] = item
    return result


def asset_identity(runtime_root, package_asset_root, *, binding, registry, definition,
                   robot_identity, dependency_reader, fresh=False):
    root = Path(runtime_root).resolve()
    package = Path(package_asset_root).absolute().parent
    fixed = registry()
    native_sources = {name: file_identity(package / name, package, fresh) for name in fixed['native_sources']}
    if any(native_sources[name]['sha256'] != expected for name, expected in fixed['native_sources'].items()):
        raise ValueError('Replay native task/controller/state loader differs from official 3.0.1')
    parameters = binding['assets']
    source_registry_robot = parameters['robot_identity'] == 'source_registry'
    robot = (registry_robot_identity(definition(), root / '.runtimes/assets/maniskill', package / 'assets', fresh=fresh)
             if source_registry_robot else robot_identity(package, fresh=fresh))
    trees = {name: {'root': str(package / relative), 'files': tree_identity(package / relative,
             fresh=fresh, skip_bytecode=not source_registry_robot)} for name, relative in TREES.items()}
    for name, filename in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        directory = Path(trees[name]['root'])
        validate_asset_references([directory / filename], directory)
    gpu = file_identity(root / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', root, fresh)
    result = {'schema_version': parameters['schema_version'], 'runtime_root': str(root), 'package_root': str(package),
              'native_sources': native_sources, 'robot': robot, 'trees': trees, 'physx_gpu_library': gpu}
    if parameters['official_assets']:
        official = {name: file_identity(package / name, package, fresh) for name in fixed['official_assets']}
        if any(official[name]['sha256'] != digest for name, digest in fixed['official_assets'].items()):
            raise ValueError('Replay official Panda/scene asset differs')
        result['official_assets'] = official
    if parameters['dependency_kind'] == 'runtime':
        result['runtime_dependencies'] = dependency_reader(package.parent, root, fresh=fresh)
    elif parameters['dependency_kind'] == 'ik':
        result['ik_dependencies'] = dependency_reader(package.parent, fresh=fresh)
    return result
