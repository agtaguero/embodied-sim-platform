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


def minimum_model_vram(model):
    """Known inference lower bound in MiB; zero explicitly means no published bound.

    Only fixed repository metadata is authority. Model/request fields cannot
    supply or reduce this quantity. Conservatively treat the source's GB figure
    as GiB (1024 MiB per GB); this is not a full simulator + policy peak budget.
    """
    import json
    from pathlib import Path
    from local_platform.vla.catalog import MODELS
    definition = MODELS.get(model.get("algorithm"))
    if definition is None or not definition.get("official_minimum_vram"):
        return 0
    runtime = definition["runtime"]
    path = Path(__file__).resolve().parents[2] / "config" / "runtime-specs" / runtime / "source.json"
    source = json.loads(path.read_bytes())
    if source.get("runtime_id") != runtime:
        raise ValueError("Trusted model resource metadata has a different runtime identity")
    value = source.get("official_inference_min_vram_gb")
    if type(value) is not int or value <= 0:
        raise ValueError("Trusted model minimum VRAM must be a positive integer GB quantity")
    return value * 1024


def require_model_vram(profile, model):
    """A trusted profile cannot lower a known model inference requirement."""
    minimum = minimum_model_vram(model)
    if minimum and (profile.resources.gpu_memory_mib < minimum or profile.gpu_class is None
                    or profile.gpu_class.memory_mib < minimum):
        raise ValueError(f"Execution profile requires at least {minimum} MiB VRAM for this model; "
                         "the simulator and other processes may require a larger verified budget")
    return minimum
