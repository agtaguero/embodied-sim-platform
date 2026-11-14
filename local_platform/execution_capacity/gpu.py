"""Explicit, whole-device NVIDIA leases for independently isolated workers."""
import csv
import io
import os
import re
import subprocess


def discover():
    result = subprocess.run([
        'nvidia-smi', '--query-gpu=index,uuid,name,memory.total,memory.free',
        '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=10, check=True)
    devices = []
    for row in csv.reader(io.StringIO(result.stdout)):
        index, uuid, name, total, free = (value.strip() for value in row)
        if not re.fullmatch(r'GPU-[a-fA-F0-9-]+', uuid):
            raise ValueError('Unexpected NVIDIA GPU UUID')
        devices.append({'index': int(index), 'uuid': uuid, 'name': name,
                        'memory_total_mib': int(total), 'memory_free_mib': int(free)})
    return devices


def select(indices):
    if not isinstance(indices, list) or len(indices) > 2 or any(type(i) is not int or i < 0 for i in indices) or len(set(indices)) != len(indices):
        raise ValueError('gpu_devices must contain at most two distinct nonnegative integer indices')
    if not indices:
        return []
    available = {row['index']: row for row in discover()}
    if any(i not in available for i in indices):
        raise ValueError('Requested NVIDIA GPU is unavailable')
    return [{k: v for k, v in available[i].items() if k != 'memory_free_mib'} for i in indices]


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
