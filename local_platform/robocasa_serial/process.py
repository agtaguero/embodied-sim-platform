"""RoboCasa result semantics over the common owned native/policy supervisor."""
from local_platform.native.policy_invocation import execute as supervise, reap_policy as reap_policy
from .results import collect


def execute(spec, **kwargs):
    return supervise(spec, benchmark="robocasa", worker_module="local_platform.robocasa_serial.worker",
                     requested_cases=sum(row["episodes"] for row in spec["configuration"]["tasks"]),
                     collect=collect, **kwargs)
