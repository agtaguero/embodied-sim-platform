"""Small engine-independent reference utilities (no rigid-body/contact physics)."""
from __future__ import annotations
import math
from .models import NativeJointMapping

def joint_to_semantic(position: float, velocity: float, mapping: NativeJointMapping):
    if not math.isfinite(position) or not math.isfinite(velocity):
        raise ValueError('nonfinite native state')
    return (position * mapping.position_scale + mapping.position_offset,
            velocity * mapping.position_scale)

def semantic_to_joint(position: float, mapping: NativeJointMapping) -> float:
    if not math.isfinite(position):
        raise ValueError('nonfinite target')
    return (position - mapping.position_offset) / mapping.position_scale

class ContinuousHold:
    """Evaluate a Boolean condition at strictly increasing simulation-time boundaries.
    A true sample at t0 starts the interval; no time before t0 is credited.
    Call exactly once per boundary. Reset between episodes. Wall time never enters.
    """
    def __init__(self, hold_ns: int):
        if hold_ns < 0:raise ValueError('negative hold')
        self.hold_ns=hold_ns
        self.reset()
    def reset(self):
        self.last_time=None
        self.since=None
    def update(self, condition: bool, time_ns: int) -> bool:
        if time_ns < 0 or (self.last_time is not None and time_ns <= self.last_time):
            raise ValueError('one evaluation per strictly increasing simulation boundary')
        self.last_time=time_ns
        if not condition:
            self.since=None
            return False
        if self.since is None:self.since=time_ns
        return time_ns-self.since >= self.hold_ns
