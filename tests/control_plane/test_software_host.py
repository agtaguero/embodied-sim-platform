"""The software suite sees one fixed host, whatever machine runs it."""
import os

from local_platform.execution_capacity import ExecutionCapacity, configuration, gpu, service
from tests.conftest import SOFTWARE_HOST_CPU_SLOTS

FAKE_UUIDS = ['GPU-00000000-0000-4000-8000-000000000000', 'GPU-00000000-0000-4000-8000-000000000001']


def test_host_gpu_visibility_and_driver_are_replaced():
    assert 'CUDA_VISIBLE_DEVICES' not in os.environ and 'NVIDIA_VISIBLE_DEVICES' not in os.environ
    assert [row['uuid'] for row in gpu.discover()] == FAKE_UUIDS


def test_resource_pool_uses_the_fixed_cpu_budget(tmp_path):
    assert service.available_slots() == configuration.available_slots() == SOFTWARE_HOST_CPU_SLOTS
    capacity = ExecutionCapacity(tmp_path).start()
    try:
        snapshot = capacity.snapshot()
        assert snapshot['cpu_slots'] == SOFTWARE_HOST_CPU_SLOTS
        assert [row['uuid'] for row in snapshot['gpu_devices']] == FAKE_UUIDS
    finally:
        capacity.close()
