"""Read and verify model rollouts without relaxing successful-demo contracts."""
import hashlib
import json
import math
from pathlib import Path
import zipfile

import numpy as np

from .rollout_format import SCHEMA, encoded

MAX_FRAME_BYTES = 2*1024**2
MAX_MANIFEST_BYTES = 256*1024
FRAME_KEYS = {'agentview_image', 'robot0_eye_in_hand_image', 'robot0_eef_pos',
              'robot0_eef_quat', 'robot0_gripper_qpos', 'integration_state'}
IDENTITY_KEYS = ('plan_id', 'attempt_id', 'source_family_id', 'split', 'implementation_sha256',
                 'model_id', 'model_manifest_sha256', 'weights_sha256', 'instance_version_id',
                 'snapshot_sha256', 'contract_sha256', 'policy_seed')


def ordinary(root, relative):
    root = Path(root)
    path = root/relative
    if (not isinstance(relative, str) or not relative or Path(relative).is_absolute()
            or '\\' in relative or any(part in ('', '.', '..') for part in relative.split('/'))
            or any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file()):
        raise ValueError('Rollout file is missing, unsafe or not ordinary')
    return path


def file_info(root, relative, format_name):
    path = ordinary(root, relative)
    hasher = hashlib.sha256()
    before = path.stat()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            hasher.update(block)
    after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('Rollout file changed during verification')
    return {'path': relative, 'sha256': hasher.hexdigest(), 'size_bytes': after.st_size, 'format': format_name}


def frame_arrays(observation, integration_state):
    arrays = {key: np.asarray(value) for key, value in observation.items()}
    arrays['integration_state'] = np.asarray(integration_state, dtype='<f8')
    validate_frame(arrays)
    return arrays


def validate_frame(arrays):
    if set(arrays) != FRAME_KEYS:
        raise ValueError('Rollout observation fields differ')
    for key, value in arrays.items():
        if value.dtype.hasobject or value.dtype.kind not in 'biuf' or not np.isfinite(value).all():
            raise ValueError('Rollout arrays must be finite numeric values')
        if key.endswith('_image'):
            if value.shape != (256, 256, 3) or value.dtype != np.uint8:
                raise ValueError('Rollout cameras require actual 256x256 uint8 RGB')
        elif key == 'integration_state':
            if value.ndim != 1 or not 1 <= len(value) <= 4096 or value.dtype != np.dtype('<f8'):
                raise ValueError('Rollout integration state is invalid')
        elif value.shape != {'robot0_eef_pos': (3,), 'robot0_eef_quat': (4,), 'robot0_gripper_qpos': (2,)}[key]:
            raise ValueError('Rollout robot state shape differs')


def read_frame(root, relative):
    path = ordinary(root, relative)
    if path.stat().st_size > MAX_FRAME_BYTES:
        raise ValueError('Rollout frame exceeds bounded size')
    with zipfile.ZipFile(path) as archive:
        items = archive.infolist()
        if (len(items) != len(FRAME_KEYS) or {item.filename for item in items} != {key+'.npy' for key in FRAME_KEYS}
                or any(item.flag_bits & 1 or item.compress_type != zipfile.ZIP_STORED for item in items)
                or sum(item.file_size for item in items) > MAX_FRAME_BYTES):
            raise ValueError('Rollout frame archive differs from bounded numeric format')
    with np.load(path, allow_pickle=False) as archive:
        arrays = {key: archive[key] for key in archive.files}
    validate_frame(arrays)
    return arrays


def _manifest(root):
    path = ordinary(root, 'rollout/manifest.json')
    if path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError('Rollout manifest exceeds bounded size')
    value = json.loads(path.read_bytes())
    if value.get('schema_version') != SCHEMA:
        raise ValueError('Unknown rollout manifest')
    return value


def report(root, manifest):
    info = file_info(root, 'rollout/manifest.json', SCHEMA)
    return {**{key: manifest[key] for key in (*IDENTITY_KEYS, 'schema_version', 'status', 'outcome', 'steps', 'frames')},
            'manifest': {key: info[key] for key in ('path', 'sha256', 'size_bytes')},
            'files': [*manifest['files'], info]}


def validate_rollout(directory, expected=None, *, require_complete=True):
    """Verify every deliverable byte; expected contains frozen identity fields."""
    root = Path(directory)
    manifest = _manifest(root)
    from local_platform.resource_evaluation.contract import validate_contract
    validate_contract(manifest['frozen_contract'])
    if manifest['contract_sha256'] != manifest['frozen_contract']['sha256']:
        raise ValueError('Rollout contract identity differs')
    if any(key not in IDENTITY_KEYS or manifest.get(key) != value for key, value in (expected or {}).items()):
        raise ValueError('Rollout differs from its frozen expected identity')
    if manifest.get('status') not in {'COMPLETE', 'DIAGNOSTIC'}:
        raise ValueError('Unknown rollout completion state')
    if require_complete and manifest['status'] != 'COMPLETE':
        raise ValueError('Incomplete or exceptional rollout cannot be published')
    steps, frames = manifest.get('steps'), manifest.get('frames')
    if type(steps) is not int or type(frames) is not int or not 0 <= steps <= 600 or not 0 <= frames <= 601:
        raise ValueError('Rollout counts are invalid')
    if steps > manifest['frozen_contract']['max_steps']:
        raise ValueError('Rollout exceeds its frozen horizon')
    files = manifest.get('files')
    if not isinstance(files, list) or len(files) != frames+1:
        raise ValueError('Rollout inventory does not match its frame count')
    names = {item['path'] for item in files}
    expected_names = {'rollout/transitions.jsonl'} | {f'rollout/frame-{index:06d}.npz' for index in range(frames)}
    if names != expected_names or len(names) != len(files):
        raise ValueError('Rollout inventory contains missing or unexpected files')
    actual = {p.relative_to(root).as_posix() for p in (root/'rollout').rglob('*') if p.is_file() or p.is_symlink()}
    if actual != names | {'rollout/manifest.json'}:
        raise ValueError('Rollout directory contains undeclared files')
    for item in files:
        if file_info(root, item['path'], item['format']) != item:
            raise ValueError('Rollout file checksum or size differs')
    previous_state_shape, frame_hashes, frame_states = None, [], []
    for index in range(frames):
        arrays = read_frame(root, f'rollout/frame-{index:06d}.npz')
        shape = arrays['integration_state'].shape
        if previous_state_shape is not None and shape != previous_state_shape:
            raise ValueError('Rollout native state shape changed')
        previous_state_shape = shape
        frame_hashes.append({key: hashlib.sha256(value.tobytes(order='C')).hexdigest()
                             for key, value in arrays.items() if key != 'integration_state'})
        frame_states.append({key: value.tolist() for key, value in arrays.items()
                             if value.ndim == 1 and key != 'integration_state'})
    substeps = manifest['native_control_substeps']
    if type(substeps) is not int or not 1 <= substeps <= 10000:
        raise ValueError('Rollout native control substeps are invalid')
    rows = []
    with ordinary(root, 'rollout/transitions.jsonl').open('rb') as stream:
        while line := stream.readline(65537):
            if len(line) > 65536 or len(rows) >= 600:
                raise ValueError('Rollout transition evidence exceeds its bound')
            row = json.loads(line)
            if row.get('step') != len(rows)+1 or row.get('inference_seq') != len(rows)+1:
                raise ValueError('Rollout transitions are not contiguous')
            if len(rows) >= len(frame_hashes) or row.get('observation_summary', {}).get('tensor_sha256') != frame_hashes[len(rows)]:
                raise ValueError('Rollout frame differs from the actual model input evidence')
            if row['observation_summary'].get('encoded_state') != frame_states[len(rows)]:
                raise ValueError('Rollout encoded robot state differs from model input')
            period = manifest['frozen_contract']['timing']['native_control_period_seconds']
            initial_time = manifest['initial_observation']['simulation_seconds']
            if (row['physics_steps'] != row['step']*substeps
                    or not math.isclose(row['simulation_time_seconds'], row['step']*period, rel_tol=1e-9, abs_tol=1e-9)
                    or not math.isclose(row['observation']['simulation_seconds']-initial_time,
                                        row['simulation_time_seconds'], rel_tol=1e-9, abs_tol=1e-9)
                    or row.get('previous_observation') != (rows[-1]['observation'] if rows else manifest['initial_observation'])):
                raise ValueError('Rollout physical observations or control timing are not aligned')
            action = np.asarray(row['raw_action'])
            applied = np.asarray(row['applied']['actuator_controls'])
            if (action.shape != (7,) or not np.isfinite(action).all() or np.any(np.abs(action) > 1)
                    or applied.ndim != 1 or not 1 <= len(applied) <= 128 or not np.isfinite(applied).all()):
                raise ValueError('Rollout raw or applied action is invalid')
            timing = manifest['frozen_contract']['timing']
            if (row['chunk_offset'] != len(rows) % timing['execution_horizon']
                    or row['execution_horizon'] != timing['execution_horizon']
                    or row['prediction_horizon'] != timing['prediction_horizon']
                    or not isinstance(row['chunk_id'], str) or not row['chunk_id']
                    or (rows and (row['chunk_offset'] > 0) != (row['chunk_id'] == rows[-1]['chunk_id']))):
                raise ValueError('Rollout model chunk evidence differs')
            rows.append(row)
    if len(rows) != steps:
        raise ValueError('Rollout action count differs')
    if manifest['status'] == 'COMPLETE':
        if frames != steps+1 or not steps or manifest['execution_status'] != 'completed':
            raise ValueError('Completed rollout requires T actions and T+1 observations')
        if manifest['final_observation'] != rows[-1]['observation']:
            raise ValueError('Rollout final physical observation differs from terminal transition')
        if manifest['outcome'] == 'SUCCESS':
            if (manifest['termination'] != 'success' or rows[-1]['success'] is not True
                    or any(row['success'] is not False for row in rows[:-1])):
                raise ValueError('Successful rollout lacks native success evidence')
        elif manifest['outcome'] == 'TASK_FAILURE':
            if (manifest['termination'] != 'time_limit' or steps != manifest['frozen_contract']['max_steps']
                    or any(row['success'] is not False for row in rows)):
                raise ValueError('Normal task failure must naturally exhaust its frozen horizon')
        else:
            raise ValueError('Exceptional rollout cannot be complete')
    elif manifest['outcome'] != 'EXECUTION_ERROR':
        raise ValueError('Diagnostics cannot claim a completed task outcome')
    if _manifest(root) != manifest:
        raise ValueError('Rollout manifest changed during verification')
    return report(root, manifest)


def iter_transitions(directory, expected=None):
    validate_rollout(directory, expected)
    with ordinary(directory, 'rollout/transitions.jsonl').open('rb') as stream:
        before = read_frame(directory, 'rollout/frame-000000.npz')
        for index, line in enumerate(stream, 1):
            after = read_frame(directory, f'rollout/frame-{index:06d}.npz')
            yield {'observation': before, 'action': json.loads(line), 'next_observation': after}
            before = after


def preview_frame(directory, index, expected=None, frozen_report=None):
    """Check the bound manifest and selected frame; never certify the whole rollout."""
    import base64
    import io
    from PIL import Image
    if frozen_report is None:
        value = validate_rollout(directory, expected)
    else:
        manifest = _manifest(directory)
        value = report(directory, manifest)
        if value != frozen_report or any(value.get(k) != v for k, v in (expected or {}).items()):
            raise ValueError('Preview manifest differs from frozen publication')
    if type(index) is not int or not 0 <= index <= value['steps']:
        raise ValueError('Preview frame must be an integer between 0 and rollout steps')
    relative = f'rollout/frame-{index:06d}.npz'
    item = next(item for item in value['files'] if item['path'] == relative)
    path = ordinary(directory, relative)
    def fingerprint():
        stat = path.stat()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    before = fingerprint()
    if file_info(directory, relative, item['format']) != item:
        raise ValueError('Preview frame changed after full validation')
    arrays = read_frame(directory, relative)
    images = {}
    for key, output in (('agentview_image', 'agentview_png_base64'),
                        ('robot0_eye_in_hand_image', 'wrist_png_base64')):
        # Stored tensors are the exact model inputs. Undo their 180-degree
        # convention to show the native camera's top-left RGB orientation.
        image = Image.fromarray(np.ascontiguousarray(arrays[key][::-1, ::-1]))
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        content = buffer.getvalue()
        if len(content) > 256*1024:
            raise ValueError('Preview PNG exceeds the 256 KiB image limit')
        images[output] = base64.b64encode(content).decode('ascii')
    manifest_info = file_info(directory, 'rollout/manifest.json', SCHEMA)
    if (fingerprint() != before or file_info(directory, relative, item['format']) != item
            or {key: manifest_info[key] for key in ('path', 'sha256', 'size_bytes')} != value['manifest']):
        raise ValueError('Rollout binding changed during preview')
    return dict(value, preview={'frame': index, 'width': 256, 'height': 256,
        'display_orientation': 'native_top_left_rgb', 'stored_orientation': 'model_input_rotated_180',
        'conversion': 'rotate_180', **images})


def main(argv=None):
    """Isolated CPU-only checker; never imports model or simulator libraries."""
    import argparse
    import os
    import resource
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--expected', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--preview-frame', type=int)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    os.environ['CUDA_VISIBLE_DEVICES'] = ''
    resource.setrlimit(resource.RLIMIT_AS, (2*1024**3, 2*1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 125))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024**2, 1024**2))
    try:
        if args.expected.stat().st_size > 65536:
            raise ValueError('Expected rollout identities exceed bounded size')
        expected = json.loads(args.expected.read_bytes())
        if not isinstance(expected, dict):
            raise ValueError('Expected rollout identities must be an object')
        frozen_report = None
        if args.report is not None:
            if args.report.stat().st_size > 1024**2:
                raise ValueError('Frozen report exceeds bounded size')
            frozen_report = json.loads(args.report.read_bytes())
        result = (validate_rollout(args.directory, expected) if args.preview_frame is None
                  else preview_frame(args.directory, args.preview_frame, expected, frozen_report))
        value = {'ok': True, 'result': result}
        if len(encoded(value)) > 1024**2:
            raise ValueError('Rollout checker output exceeds 1 MiB')
    except Exception as exc:
        value = {'ok': False, 'error': str(exc)[:500]}
    with args.output.open('xb') as stream:
        stream.write(encoded(value))
    return 0 if value['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
