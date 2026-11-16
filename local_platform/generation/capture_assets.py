"""Frozen, package-local Panda assets for the two registered capture tasks."""
from pathlib import Path
import hashlib
import subprocess
import json
import struct
import xml.etree.ElementTree as ET

from local_platform.native.content import digest
from local_platform.native.environment import allowed_environment


def _xml(path):
    try:
        return ET.parse(path).getroot()
    except (ET.ParseError, UnicodeError) as exc:
        raise ValueError('Invalid native capture URDF/mesh XML') from exc


def _self_contained_glb(path):
    with path.open('rb') as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError('Truncated capture GLB header')
        magic, version, length = struct.unpack('<4sII', header)
        if magic != b'glTF' or version != 2 or length != path.stat().st_size:
            raise ValueError('Unsupported capture GLB header')
        found = False
        while stream.tell() < length:
            chunk = stream.read(8)
            if len(chunk) != 8:
                raise ValueError('Truncated capture GLB chunk')
            size, kind = struct.unpack('<II', chunk)
            if stream.tell() + size > length:
                raise ValueError('Truncated capture GLB payload')
            if kind == 0x4e4f534a:
                if found or size > 32 * 1024**2:
                    raise ValueError('Unsupported capture GLB metadata')
                model = json.loads(stream.read(size))
                if not isinstance(model, dict):
                    raise ValueError('Invalid capture GLB metadata')
                for field in ('buffers', 'images'):
                    if not isinstance(model.get(field, []), list):
                        raise ValueError('Invalid capture GLB resource list')
                    for value in model.get(field, []):
                        if not isinstance(value, dict):
                            raise ValueError('Invalid capture GLB resource')
                        if 'uri' in value and (not isinstance(value['uri'], str) or not value['uri'].startswith('data:')):
                            raise ValueError('Unregistered external capture GLB resource')
                found = True
            else:
                stream.seek(size, 1)
        if not found:
            raise ValueError('Missing capture GLB metadata')


def panda_identity(python):
    probe = subprocess.run([python, '-c', "import importlib.metadata as m;print(m.distribution('mani-skill').locate_file('mani_skill/assets/robots/panda'))"],
                           capture_output=True, text=True, timeout=15, check=True, env=allowed_environment())
    root = Path(probe.stdout.strip()).resolve()
    if not root.is_dir():
        raise ValueError('Cannot resolve the installed capture Panda asset tree')
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Capture Panda assets must be regular package files')
        if path.is_file():
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
            if path.suffix.lower() == '.glb':
                _self_contained_glb(path)
            if path.suffix.lower() == '.dae':
                for image in _xml(path).iter():
                    if image.tag.rsplit('}', 1)[-1] == 'image':
                        # Installed Panda meshes have no external image references.
                        raise ValueError('Unregistered external Panda mesh image dependency')
    urdf = root / 'panda_v2.urdf'
    for node in _xml(urdf).iter():
        if node.tag in {'mesh', 'texture'} and node.get('filename'):
            ref = node.get('filename')
            allowed = {'.dae', '.stl', '.glb'} if node.tag == 'mesh' else {'.png', '.jpg', '.jpeg'}
            if Path(ref).suffix.lower() not in allowed:
                raise ValueError('Unregistered Panda mesh/material resource format')
            resolved = (root / ref).resolve()
            if ':' in ref or not resolved.is_relative_to(root) or not resolved.is_file():
                raise ValueError('Capture Panda URDF resource escapes its frozen tree')
    return {'root': str(root), 'urdf': str(urdf), 'sha256': digest(files), 'file_count': len(files)}


def verify_panda_assets(execution):
    actual = panda_identity(execution['python'])
    if actual != execution.get('capture_robot_assets'):
        raise ValueError('Capture robot assets changed after session freeze')
    return actual


def robotwin_identity(source):
    root = (Path(source) / 'assets/embodiments/aloha-agilex').resolve()
    urdf = root / 'urdf/arx5_description_isaac.urdf'
    pending = [root / name for name in ('config.yml', 'srdf/arx5_description_isaac.srdf', 'curobo_left.yml',
                                      'curobo_right.yml', 'collision_aloha_left.yml', 'collision_aloha_right.yml')]
    pending.append(urdf)
    files = {}
    while pending:
        path = pending.pop()
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError('Capture RoboTwin robot resource escapes its frozen tree')
        path = path.resolve()
        name = path.relative_to(root).as_posix()
        if name in files:
            continue
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        refs = []
        if path.suffix.lower() == '.urdf':
            refs = [node.get('filename') for node in _xml(path).iter() if node.tag in {'mesh', 'texture'} and node.get('filename')]
        elif path.suffix.lower() == '.dae':
            for image in _xml(path).iter():
                if image.tag.rsplit('}', 1)[-1] == 'image':
                    for node in image:
                        if node.tag.rsplit('}', 1)[-1] == 'init_from':
                            if list(node):
                                raise ValueError('Unsupported native capture mesh image initializer')
                            refs.append(node.text)
        elif path.suffix.lower() not in {'.yml', '.srdf', '.stl', '.png', '.jpg', '.jpeg'}:
            raise ValueError('Unregistered capture mesh/material format')
        for ref in refs:
            if not ref or any(v in ref for v in (':', '%', '\\', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('Unsupported external native capture resource URI')
            pending.append(path.parent / ref)
    return {'root': str(root), 'urdf': str(urdf), 'sha256': digest(files), 'file_count': len(files)}
