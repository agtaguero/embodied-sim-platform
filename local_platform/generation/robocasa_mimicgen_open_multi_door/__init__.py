"""Exact registered dynamic-door provider using the shared official flow."""
from ..robocasa_shared.mimicgen_dynamic import generate as generate_dynamic
from .runtime import verify_execution
from .lineage import validate_dynamic_stages


def generate(spec, output_dir, emit):
    return generate_dynamic(spec, output_dir, emit, verify_execution=verify_execution,
                            validate_dynamic_stages=validate_dynamic_stages)
