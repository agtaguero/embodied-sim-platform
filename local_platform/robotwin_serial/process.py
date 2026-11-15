"""RoboTwin result semantics over the common owned native/policy supervisor."""
from local_platform.native.policy_invocation import execute as supervise, reap_policy as reap_policy
from .results import collect


def execute(spec, **kwargs):
    return supervise(spec, benchmark="robotwin", worker_module="local_platform.robotwin_serial.worker",
                     requested_cases=spec["configuration"]["episodes"], collect=collect, **kwargs)
