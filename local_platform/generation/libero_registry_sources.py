"""Fixed complete LIBERO task registry; missing/unvalidated sources stay blocked."""
from __future__ import annotations

from pathlib import Path
import re

from local_platform.data_assets.dataset import read_json
from .source_replay import checked_file, file_hash, inspect_source

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / 'config/generation/libero-official-registry.json'
REVISION = 'f13aa24a3da8c43c7225569f28c562979fa0e35a'
PROVIDER = 'libero_registry_source_replay'


def registry():
    value = read_json(REGISTRY_PATH)
    if value.get('schema_version') != 'generation-libero-registry.v1' or value.get('source_revision') != REVISION:
        raise ValueError('Invalid fixed LIBERO source registry')
    entries = value['entries']
    if len(entries) != 130 or len({entry['task_id'] for entry in entries}) != 130:
        raise ValueError('LIBERO registry must contain exactly 130 unique tasks')
    sources = [entry['source'] for entry in entries if 'source' in entry]
    if len(sources) != 124 or len({s['id'] for s in sources}) != 124:
        raise ValueError('LIBERO registry must preserve six existing bindings and add 124 unique sources')
    for entry in entries:
        if 'source' not in entry:
            if set(entry) != {'task_id', 'suite', 'existing_binding'}:
                raise ValueError('Invalid existing LIBERO binding reference')
            continue
        source = entry['source']
        native_id = source['task_id'].split('/', 1)[-1]
        expected_url = f'https://huggingface.co/datasets/yifengzhu-hf/LIBERO-datasets/resolve/{REVISION}/{entry["suite"]}/{native_id}_demo.hdf5'
        if (source['task_id'] != entry['task_id'] or source['url'] != expected_url or
                source['source_revision'] != REVISION or not re.fullmatch(r'libero-official-(10|90|goal|object|spatial)-\d{3}', source['id']) or
                source['benchmark_id'] != 'libero' or source['robot_id'] != 'Panda' or source['control_mode'] != 'OSC_POSE' or
                source['archive'] != 'hdf5' or not isinstance(source['size_bytes'], int) or not 0 < source['size_bytes'] < 4*1024**3 or
                not re.fullmatch('[0-9a-f]{64}', source['sha256']) or
                source['files'] != {'trajectory.h5': {k:source[k] for k in ('sha256', 'size_bytes')}}):
            raise ValueError('Invalid pinned LIBERO source binding')
    return value


def definitions():
    return [entry['source'] for entry in registry()['entries'] if 'source' in entry]


def definition(source_id):
    for source in definitions():
        if source['id'] == source_id:
            return source
    raise ValueError('Unregistered LIBERO source')


def source_identity(source_id, runtime_root, *, fresh=False):
    source = definition(source_id)
    directory = Path(runtime_root) / '.local-data/source-replay' / source_id
    path = directory / 'manifest.json'
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError('官方示范尚未准备，请运行 prepare_libero_registry.py：' + source_id)
    manifest = read_json(path)
    files = {name:checked_file(directory/name, expected, fresh=fresh) for name, expected in source['files'].items()}
    if (manifest.get('schema_version') != 'generation-source.v1' or manifest.get('source') != source or not manifest.get('episodes')):
        raise ValueError('LIBERO source manifest differs from the fixed registry')
    if fresh and inspect_source(source, directory) != manifest['episodes']:
        raise ValueError('LIBERO source episode index changed')
    return {'source':source, 'directory':str(directory.absolute()), 'files':files,
            'source_metadata':{}, 'episodes':manifest['episodes'], 'manifest_sha256':file_hash(path)}


def verify_source(spec):
    fixed = spec['execution']['official_source']
    from .identity import verified_release
    current = fixed if verified_release(spec) else source_identity(fixed['source']['id'], spec['execution']['runtime_root'], fresh=True)
    if current != fixed:
        raise ValueError('LIBERO source differs from the frozen plan')
    for key in ('task_id', 'benchmark_id', 'robot_id', 'control_mode'):
        if current['source'][key] != spec['recipe'][key]:
            raise ValueError('LIBERO source binding differs: ' + key)
    if (spec['recipe']['provider'] != PROVIDER or spec['recipe']['method'] != 'SOURCE_REPLAY' or
            spec['request']['max_candidates'] > len(current['episodes'])):
        raise ValueError('LIBERO source provider or finite candidate budget differs')
    return current
