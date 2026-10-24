"""Declarative policy/environment bindings. No simulator or model is imported here."""
from .bindings import (INPUT_PROFILE, OUTPUT_PROFILE, SCHEMA_VERSION, LEGACY_SCHEMA_VERSION,
                       make_evaluation_protocol, resolve_binding, validate_binding)

verify_binding = validate_binding

__all__ = ["INPUT_PROFILE", "OUTPUT_PROFILE", "SCHEMA_VERSION", "LEGACY_SCHEMA_VERSION",
           "resolve_binding", "make_evaluation_protocol", "validate_binding", "verify_binding"]
