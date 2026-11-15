"""Lossless official RoboCasa input helpers, independent of provider/task bindings."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import numpy as np

from local_platform.data_assets.dataset import read_json
from local_platform.runners.robocasa import verified_source

SCHEMA = 'robocasa-mimicgen-input.v1'
HELPER = 'robocasa/utils/lerobot_utils.py'


def _official_forward(runtime_root):
    """Load just the pinned pure permutation, without importing the simulator."""
    source = Path(runtime_root) / '.runtimes/sources/robocasa-source'
    identity = verified_source('robocasa', source)
    path = source / HELPER
    raw = path.read_bytes()
    tree = ast.parse(raw, filename=str(path))
    mapping = None
    function = None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name)
                and t.id == 'ACTION_KEY_ORDERING_HDF5' for t in node.targets)):
            mapping = ast.literal_eval(node.value)
        if isinstance(node, ast.FunctionDef) and node.name == 'reorder_hdf5_action':
            function = node
    if mapping is None or function is None:
        raise ValueError('Pinned official action conversion helper is missing')
    # The clean frozen repository check above binds this trusted pure function.
    # Avoid running lerobot_utils module imports (including renderer dependencies).
    namespace = {'np': np, 'ACTION_KEY_ORDERING_HDF5': mapping}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), namespace)
    return mapping, namespace['reorder_hdf5_action'], dict(
        source=identity, path=HELPER, sha256=hashlib.sha256(raw).hexdigest())


def _native_actions(raw, modality, mapping, forward):
    if (not isinstance(raw, np.ndarray) or raw.dtype != np.dtype('float64')
            or raw.ndim != 2 or raw.shape[1] != 12 or not len(raw)
            or not np.isfinite(raw).all()):
        raise ValueError('Source actions require finite float64 T by 12 values')
    info = modality.get('action')
    if not isinstance(info, dict) or set(info) != set(mapping):
        raise ValueError('Source action modality differs from the official mapping')
    native = np.empty_like(raw)
    source_columns, native_columns = [], []
    for key, (start, end) in mapping.items():
        item = info[key]
        lo, hi = item.get('start'), item.get('end')
        if (item.get('original_key') != 'action' or type(lo) is not int
                or type(hi) is not int or not 0 <= lo < hi <= 12
                or not 0 <= start < end <= 12 or hi-lo != end-start):
            raise ValueError('Source action modality has an invalid slice')
        source_columns.extend(range(lo, hi))
        native_columns.extend(range(start, end))
        native[:, start:end] = raw[:, lo:hi]
    if sorted(source_columns) != list(range(12)) or sorted(native_columns) != list(range(12)):
        raise ValueError('Source action modality must be a bijective permutation')
    roundtrip = forward(native, modality)
    if (roundtrip.dtype != raw.dtype or roundtrip.shape != raw.shape
            or roundtrip.tobytes() != raw.tobytes()):
        raise ValueError('Official forward action conversion is not bitwise reversible')
    return np.ascontiguousarray(native)


def _read_actions(path):
    import pyarrow.parquet as pq

    column = pq.read_table(path, columns=['action'])['action'].combine_chunks()
    if column.null_count or column.values.null_count:
        raise ValueError('Source actions contain null values')
    return np.asarray(column.values.to_numpy(zero_copy_only=False)).reshape(len(column), -1)


def _metadata(data, source):
    meta = read_json(data/'extras/dataset_meta.json')
    env = meta.get('env_args')
    if not isinstance(env, dict) or not isinstance(env.get('env_kwargs'), dict):
        raise ValueError('Source env_args are missing or invalid')
    kwargs = env['env_kwargs']
    controller = kwargs.get('controller_configs', {})
    if (env.get('env_name') != source['task_id'] or env.get('type') != 1
            or kwargs.get('env_name') != source['task_id']
            or kwargs.get('robots') != source['robot_id']
            or controller.get('type') != 'HYBRID_MOBILE_BASE'
            or controller.get('body_parts', {}).get('right', {}).get('type') != 'OSC_POSE'):
        raise ValueError('Source task, robot or controller differs from fixed registry')
    for key, value in source['source_collection_versions'].items():
        if meta.get(key) != value:
            raise ValueError('Source collection version differs: '+key)
    if type(meta.get('total')) is not int or meta['total'] <= 0:
        raise ValueError('Source sample count is invalid')
    return meta


def _array_record(value):
    return dict(dtype=value.dtype.str, shape=list(value.shape),
                sha256=hashlib.sha256(value.tobytes()).hexdigest())
