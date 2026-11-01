"""Immutable protocol metadata and deterministic case plans; no native execution."""

from .catalog import ProtocolError, digest, get_protocol, inspect_sources, list_protocols
from .planning import expand_plan, verify_plan

__all__ = ["ProtocolError", "digest", "get_protocol", "inspect_sources", "list_protocols",
           "expand_plan", "verify_plan"]
