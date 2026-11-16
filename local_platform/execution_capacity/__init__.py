"""Persistent, single-host execution slots shared by platform supervisors."""

from .resources import Resources, ResourceRequest
from .service import (
    CapacityConflict,
    CapacityOwnershipError,
    CapacityUnavailable,
    ExecutionCapacity,
    ExecutionLease,
    InheritedLeaseBusy,
    LeaseLostError,
)

__all__ = ["CapacityConflict", "CapacityOwnershipError", "CapacityUnavailable", "ExecutionCapacity",
           "ExecutionLease", "InheritedLeaseBusy", "LeaseLostError", "Resources", "ResourceRequest"]
