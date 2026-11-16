"""Resource ownership for explicitly isolated offline validation invocations.

These pools coordinate every child of one invocation. They do not coordinate
independent platform instances or replace a deployment scheduler.
"""
from contextlib import contextmanager

from local_platform.execution_capacity import ExecutionCapacity


@contextmanager
def diagnostic_pool(directory, *, gpu=None, cpu_threads=None):
    capacity = ExecutionCapacity(directory).start()
    try:
        if gpu is not None:
            selected = int(gpu) if gpu.isdecimal() else gpu
            capacity.configure(gpu_devices=[selected])
        if cpu_threads is not None:
            capacity.configure(task_cpu_slots=cpu_threads, execution_cpu_slots=cpu_threads)
        yield capacity
    finally:
        if capacity.snapshot()['active_count']:
            raise RuntimeError('Diagnostic processes still own resources; capacity ownership is retained')
        capacity.close()


@contextmanager
def diagnostic_lease(directory, identifier, *, mode, gpu=None, cpu_threads=None):
    with diagnostic_pool(directory, gpu=gpu, cpu_threads=cpu_threads) as capacity:
        with capacity.claim('offline_validation', identifier, mode=mode, workload='execution') as lease:
            yield lease
