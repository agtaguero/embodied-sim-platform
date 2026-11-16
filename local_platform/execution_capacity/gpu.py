"""Explicit, whole-device NVIDIA leases for independently isolated workers."""
import csv
import io
import json
import os
import re
import subprocess
import sys


def discover():
    result = subprocess.run([
        'nvidia-smi', '--query-gpu=index,uuid,name,memory.total,memory.free,gpu_recovery_action',
        '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=10)
    devices = []
    for row in csv.reader(io.StringIO(result.stdout)):
        # Faulted devices can emit diagnostics beside healthy CSV rows.
        if len(row) != 6:
            continue
        index, uuid, name, total, free, recovery = (value.strip() for value in row)
        if (not re.fullmatch(r'GPU-[a-fA-F0-9-]+', uuid) or
                not all(value.isdecimal() for value in (index, total, free))):
            continue
        # A GPU can still enumerate while the driver requires a node reboot.
        # Unsupported/unknown recovery states fail closed as well.
        if recovery.lower() != 'none':
            continue
        devices.append({'index': int(index), 'uuid': uuid, 'name': name,
                        'memory_total_mib': int(total), 'memory_free_mib': int(free)})
    devices = _visible_devices(devices)
    if not devices:
        raise OSError("No healthy NVIDIA GPU is visible in this process allocation")
    return devices


# Resolve CUDA ordinals through the actual driver in an isolated process. They
# can be remapped and must never be treated as nvidia-smi physical indices.
_CUDA_VISIBLE_UUIDS = """
import ctypes, json, uuid
cuda = ctypes.CDLL('libcuda.so.1')
if cuda.cuInit(0) != 0:
    raise RuntimeError('CUDA initialization failed')
count = ctypes.c_int()
if cuda.cuDeviceGetCount(ctypes.byref(count)) != 0:
    raise RuntimeError('CUDA enumeration failed')
values = []
for ordinal in range(count.value):
    device = ctypes.c_int()
    value = (ctypes.c_ubyte * 16)()
    if cuda.cuDeviceGet(ctypes.byref(device), ordinal) != 0 or cuda.cuDeviceGetUuid_v2(ctypes.byref(value), device) != 0:
        raise RuntimeError('CUDA UUID query failed')
    values.append('GPU-' + str(uuid.UUID(bytes=bytes(value))))
print(json.dumps(values))
"""


def _cuda_visible_uuids():
    result = subprocess.run([sys.executable, '-c', _CUDA_VISIBLE_UUIDS],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise OSError('CUDA visible-device UUID query failed')
    values = json.loads(result.stdout)
    if (not isinstance(values, list) or any(not isinstance(value, str) or
            re.fullmatch(r'GPU-[a-fA-F0-9-]+', value) is None for value in values)):
        raise ValueError('CUDA visible-device query returned invalid UUIDs')
    return set(values)


def _visible_devices(devices):
    allocation = os.environ.get('NVIDIA_VISIBLE_DEVICES')
    if allocation is not None and allocation != 'all':
        tokens = [value.strip() for value in allocation.split(',')]
        # none/void/empty/MIG/unknown assignments cannot grant whole GPUs.
        if any(not (value.isdecimal() or re.fullmatch(r'GPU-[a-fA-F0-9-]+', value)) for value in tokens):
            return []
        # Numeric tokens select HOST devices when the container is created.
        # Its nvidia-smi indices may be renumbered, so the current enumeration
        # is authoritative; do not reinterpret the host indices here. UUID-only
        # allocations can still be intersected without assuming an index map.
        if all(value.startswith('GPU-') for value in tokens):
            devices = [row for row in devices if row['uuid'] in tokens]
    if not devices:
        return []
    mask = os.environ.get('CUDA_VISIBLE_DEVICES')
    if mask is None:
        return devices
    if mask.strip() in {'', '-1'}:
        return []
    tokens = [value.strip() for value in mask.split(',')]
    if all(value.startswith('GPU-') for value in tokens):
        # Full UUID masks need no ordinal interpretation. Unknown tokens fail
        # closed rather than skipping an invalid entry and exposing later GPUs.
        available = {row['uuid'] for row in devices}
        allowed = set(tokens) if len(set(tokens)) == len(tokens) and set(tokens) <= available else set()
    else:
        allowed = _cuda_visible_uuids()
    return [row for row in devices if row['uuid'] in allowed]


def select(devices):
    if not isinstance(devices, list) or any(
            not (type(value) is int and value >= 0 or isinstance(value, str)
                 and re.fullmatch(r'GPU-[a-fA-F0-9-]+', value)) for value in devices):
        raise ValueError('gpu_devices must contain distinct nonnegative indices or GPU UUIDs')
    if not devices:
        return []
    available = discover()
    selected = []
    for value in devices:
        row = next((row for row in available if row['index'] == value or row['uuid'] == value), None)
        if row is None:
            raise ValueError('Requested NVIDIA GPU is unavailable in this process allocation')
        if any(item['uuid'] == row['uuid'] for item in selected):
            raise ValueError('gpu_devices must select distinct GPUs')
        selected.append({key: value for key, value in row.items() if key != 'memory_free_mib'})
    return selected


def child_environment(uuid, environment=None):
    env = dict(os.environ if environment is None else environment)
    if uuid:
        # CUDA numbering in each child is private: its assigned physical GPU is
        # always logical cuda:0. Never mutate the threaded supervisor's environ.
        env.update(CUDA_VISIBLE_DEVICES=uuid, CUDA_DEVICE_ORDER='PCI_BUS_ID',
                   SIM_PLATFORM_ASSIGNED_GPU=uuid)
    return env


def run_supports_gpu_lease(run):
    if run.get('source_kind') == 'maniskill_native':
        return True
    return (not run.get('source_kind') and run.get('benchmark_id') == 'maniskill'
            and run.get('purpose', 'environment_smoke_test') == 'environment_smoke_test')


def generation_supports_gpu_lease(plan):
    # These providers use CUDA PhysX and select their render device through
    # SAPIEN's CUDA device mapping. MuJoCo/EGL and external model services still
    # require separate device/identity verification and retain global exclusivity.
    provider = plan.get('recipe', {}).get('provider', '')
    return provider == 'maniskill_official_ppo' or provider.startswith('maniskill_official_ppo_')
