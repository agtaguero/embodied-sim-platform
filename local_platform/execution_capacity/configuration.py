"""Deployment settings shared by the independent run and generation queues."""
import os

from local_platform.native.cpu_resources import available_slots, _positive


def dispatch_workers(snapshot=None):
    value = os.environ.get('SIM_PLATFORM_DISPATCH_WORKERS')
    if value is not None:
        return _positive(value, 'SIM_PLATFORM_DISPATCH_WORKERS')
    if snapshot is None:
        return available_slots()
    if snapshot.get('cpu_slots') is None or snapshot.get('task_cpu_slots') is None:
        return 0  # The pool is unavailable (closed or ownership lost): dispatch nothing.
    return max(1, snapshot['cpu_slots'] // snapshot['task_cpu_slots'])
