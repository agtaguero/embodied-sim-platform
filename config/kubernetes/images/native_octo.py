"""Verify Octo and the native Simpler policy imports without a checkpoint or simulator."""

from hashlib import sha256
import importlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import sys
import sysconfig
import tempfile


def documentation_owner(path, hashes):
    """The two locked distributions share a Sphinx config. Record whose bytes the installer retained."""
    if path != path.resolve() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("Unexpected Sphinx configuration path")
    digest = sha256(path.read_bytes()).hexdigest()
    owners = [name for name, value in hashes.items() if value == digest]
    if len(owners) != 1:
        raise ValueError("Unknown installed docs/conf.py")
    return owners[0]


def deny_documentation(event, args):
    # Applied only to this CPU import probe. Neither implementation may consult the conflicting file.
    if event == "open" and args and isinstance(args[0], (str, bytes)):
        path = Path(os.fsdecode(args[0]))
        if (path.parts[-2:] == ("docs", "conf.py")
                or (path.parts[-3:-1] == ("docs", "__pycache__") and path.name.startswith("conf."))):
            raise ValueError("Octo inference imports attempted to open docs/conf.py")
    if event == "import" and args and args[0] == "docs.conf":
        raise ValueError("Octo inference imports attempted to load docs.conf")


def require_source(module, root, relative):
    if Path(module.__file__).resolve(strict=True) != root / relative:
        raise ValueError("Octo policy import outside its registered source: " + relative)


def main():
    root = Path.cwd()
    if ((os.getuid(), os.getgid()) != (1000, 1000) or os.access(root, os.W_OK)
            or Path(sys.prefix) != root / ".runtimes/envs/policy-octo" or sys.version_info[:3] != (3, 10, 12)
            or not sys.flags.isolated or not sys.dont_write_bytecode):
        raise ValueError("Expected the independent Octo interpreter as the image user")
    os.environ.update(JAX_PLATFORMS="cpu", CUDA_VISIBLE_DEVICES="", TF_NUM_INTEROP_THREADS="1",
                      TF_NUM_INTRAOP_THREADS="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    family = root / "config/runtime-specs/policy-octo"
    spec = json.loads((family / "source.json").read_bytes())
    pins = json.loads((family / "image-inputs/candidate.json").read_bytes())
    lock = Path("/opt/native-build/locks/policy-octo.txt")
    if sha256(lock.read_bytes()).hexdigest() != pins["runtime_lock_sha256"] or metadata.version("octo") != "0.0.0":
        raise ValueError("Octo package lock or editable provider changed")
    docs = Path(sysconfig.get_path("purelib")) / "docs/conf.py"
    owner = documentation_owner(docs, pins["docs_conf_sha256"])
    sys.addaudithook(deny_documentation)
    sys.path.insert(0, str(root))
    from local_platform.vla import octo, octo_worker
    from local_platform.simpler_execution import policy_worker

    if octo_worker.load_policy is not octo.load_policy or policy_worker.load_policy is not octo.load_policy:
        raise ValueError("Octo worker binding changed")
    source = root / spec["source_directory"]
    bridge = root / ".runtimes/sources/simpler-source"
    policy = spec["native_policy"]
    octo.verify_source(source, spec["revision"])
    octo.expose_policy_source(bridge, policy["revision"])
    for folder, files in ((source, spec["files"]), (bridge, {policy["path"]: policy["sha256"]})):
        for name, digest in files.items():
            if sha256((folder / name).read_bytes()).hexdigest() != digest:
                raise ValueError("Octo input changed: " + name)
    import tensorflow as tf
    from etils import epath

    # Match the directory stat Orbax performs on the mounted checkpoint step.
    with tempfile.TemporaryDirectory() as step:
        info = epath.Path(step).stat()
        if not (info.is_directory and info.owner and info.group):
            raise ValueError("Octo cannot resolve checkpoint ownership as the runtime user")

    if tf.config.list_physical_devices("GPU"):
        raise ValueError("Unexpected GPU visible during Octo import verification")
    model = importlib.import_module("octo.model.octo_model")
    native = importlib.import_module("simpler_env.policies.octo.octo_model")
    action = importlib.import_module("simpler_env.utils.action.action_ensemble")
    require_source(model, source, "octo/model/octo_model.py")
    require_source(native, bridge, policy["path"])
    require_source(action, bridge, "simpler_env/utils/action/action_ensemble.py")
    import jax

    if (native.OctoModel is not model.OctoModel or native.ActionEnsembler is not action.ActionEnsembler
            or not callable(model.OctoModel.load_pretrained)
            or any(not callable(getattr(native.OctoInference, method)) for method in ("reset", "step", "visualize_epoch"))
            or any(d.platform != "cpu" for d in jax.devices()) or "docs.conf" in sys.modules):
        raise ValueError("Octo CPU policy interface or import provenance changed")
    print(json.dumps(dict(source=spec["revision"], bridge=policy["revision"], model_import=True,
                          inference_import=True, docs_conf_provider=owner, docs_conf_matches_reference=owner == "optax",
                          docs_conf_used=False, checkpoint_stat=True, weights_loaded=False, inference_verified=False), sort_keys=True))


if __name__ == "__main__":
    main()
