"""Trusted execution requirements; clients cannot downgrade native resources."""

GPU_BENCHMARKS = frozenset({"maniskill", "libero", "robocasa", "robotwin", "simpler", "robodojo", "isaaclab"})


def run_mode(run):
    if run.get("source_kind") in {"model_generation", "protocol_cases", "robotwin_native", "robocasa_native_stream"}:
        # Retired queued records only execute rejection and dependent-record
        # cleanup. They must not require a GPU to finish that bookkeeping.
        return "cpu_shared"
    if run.get("benchmark_id") in GPU_BENCHMARKS:
        return "gpu"
    if run.get("source_kind") == "qualified_composed_instances":
        return "gpu"
    raise ValueError("Execution entrypoint has no declared resource requirement")
