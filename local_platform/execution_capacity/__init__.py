"""Persistent, single-host execution slots shared by platform supervisors."""

from .service import (
    CapacityConflict,
    CapacityOwnershipError,
    ExecutionCapacity,
    ExecutionLease,
    InheritedLeaseBusy,
    LeaseLostError,
)

__all__ = ["CapacityConflict", "CapacityOwnershipError", "ExecutionCapacity",
           "ExecutionLease", "InheritedLeaseBusy", "LeaseLostError"]
