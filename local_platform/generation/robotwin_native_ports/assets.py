"""Strict immutable asset inputs for the original Aloha task port."""
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import math

from .source import JOINTS


def read_manifest(directory, expected_sha256=None):
    directory = Path(directory).resolve(strict=True)
    raw = (directory / 'manifest.json').read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and sha != expected_sha256:
        raise ValueError('RoboTwin port asset manifest changed')
    manifest = json.loads(raw)
    if not isinstance(manifest, dict):
        raise ValueError('Native port manifest must be an object')
    binding = ('robotwin-native-port-assets.v1', 'ea8b21121ebb3cd201ff5b3fe361944ac94eda3f',
               'stack_blocks_two', 'clean', 'aloha-agilex')
    if tuple(manifest.get(k) for k in ('schema_version','source_revision','task_id','task_config','robot_id')) != binding:
        raise ValueError('RoboTwin native asset binding differs')
    files = manifest.get('files')
    if not isinstance(files, dict) or not 4 <= len(files) <= 2048:
        raise ValueError('Invalid RoboTwin native asset file list')
    if not {'aloha.urdf','aloha.srdf','embodiment.yml','native-physics.json'} <= files.keys():
        raise ValueError('Native robot descriptions/physical defaults are missing')
    for name, digest in files.items():
        if not isinstance(name, str) or Path(name).name != name or name.startswith('.'):
            raise ValueError('Native port asset must be a local filename')
        path = directory / name
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Native port asset file changed: '+name)
    try:
        robot = ET.parse(directory/'aloha.urdf').getroot()
    except ET.ParseError as exc:
        raise ValueError('Invalid native robot XML') from exc
    for mesh in robot.findall('.//mesh'):
        if mesh.get('filename') not in files:
            raise ValueError('Native mesh reference leaves frozen asset set')
    visuals = manifest.get('robot_visuals')
    if not isinstance(visuals, list) or not visuals or any(not isinstance(v, dict) for v in visuals):
        raise ValueError('Native visual records are missing')
    for entry in visuals:
        if (entry.get('mesh') not in files
                or any(entry.get(key) is not None and entry[key] not in files for key in ('texture','source_image'))):
            raise ValueError('Native visual reference leaves frozen asset set')
        obj = (directory / entry['mesh']).read_text().splitlines()
        if any(line.lstrip().startswith(('mtllib ', 'usemtl ')) for line in obj):
            raise ValueError('Native OBJ material must be explicitly bound by the manifest')
        if entry.get('texture') and (not entry.get('uv_count')
                or sum(line.startswith('vt ') for line in obj) != entry['uv_count']):
            raise ValueError('Native image texture lost its source UV coordinates')
    physics = json.loads((directory/'native-physics.json').read_text())
    if (not isinstance(physics, dict) or physics.get('sapien_version') != '3.0.0b1'
            or physics.get('srdf_applied') is not False or physics.get('active_joint_order') != JOINTS):
        raise ValueError('Native loader physical metadata differs')
    drives = physics.get('drive_properties', {})
    if not isinstance(drives, dict) or set(drives) != set(JOINTS):
        raise ValueError('Native drive metadata is incomplete')
    for drive in drives.values():
        if (not isinstance(drive, dict) or drive.get('stiffness') != 1000 or drive.get('damping') != 200
                or drive.get('mode') != 'force' or not isinstance(drive.get('force_limit'), (float,int))
                or not math.isfinite(drive['force_limit']) or drive['force_limit'] < 1e30):
            raise ValueError('Native actual drive properties changed')
    if physics.get('ground', {}).get('material') != [0.30000001192092896,0.30000001192092896,0.10000000149011612]:
        raise ValueError('Native ground material differs from pinned loader defaults')
    return manifest, physics, sha
