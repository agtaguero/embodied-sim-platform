"""Deployment settings shared by the independent run and generation queues."""
import os

from local_platform.native.cpu_resources import available_slots, _positive


def dispatch_workers(snapshot=None):
    value = os.environ.get('SIM_PLATFORM_DISPATCH_WORKERS')
    if value is not None:
        return _positive(value, 'SIM_PLATFORM_DISPATCH_WORKERS')
    if snapshot is None:
        return available_slots()
    return max(1, snapshot['cpu_slots'] // snapshot['task_cpu_slots'])
