"""Selected checkpoint execution roots, separate from model registration lifecycle."""
from local_platform.native.source_identity import execution_sources
from .catalog import MODELS, ROOT


def implementation_sources(key):
    """Bind policy entry points, the selected dynamic adapter and their import closure."""
    definition = MODELS[key]
    names = ["local_platform/" + name for name in (
        "vla/source_identity.py", "models/policy_runtime.py", "models/policy_client.py", "vla/validate.py",
        "vla/libero_metric_worker.py", "vla/" + definition["module"] + ".py")]
    names += ["contracts/policy.proto", "contracts/policy_v2.proto"]
    spec_dir = ROOT / "config/runtime-specs" / definition["runtime"]
    names += [path.relative_to(ROOT).as_posix() for path in (spec_dir / "source.json", spec_dir / "checkpoint.json",
                                                             spec_dir / "upstream-model-metadata.json") if path.is_file()]
    return execution_sources(names)
