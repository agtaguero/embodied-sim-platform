"""Check each OpenPI image's own interpreter, package set and inference imports on CPU."""

from hashlib import sha256
from importlib import import_module, metadata
import json
import os
from pathlib import Path
import platform
import re
from runpy import run_path
import subprocess
import sys


BASE = "policy-pi05"
FORK = "policy-pi05-robocasa"


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def packages(specifications, family):
    reference = json.loads((specifications / BASE / "installed-packages.json").read_bytes())
    expected = {canonical(p["name"]): p["version"] for p in reference["packages"]}
    if family == FORK:
        for line in (specifications / FORK / "runtime-extra.lock").read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                name, version = line.split()[0].split("==")
                if expected.setdefault(canonical(name), version) != version:
                    raise ValueError("Conflicting RoboCasa package supplement")
    installed = {}
    for dist in metadata.distributions():
        name = canonical(dist.metadata["Name"])
        if name in installed:
            raise ValueError("Duplicate OpenPI runtime package: " + name)
        installed[name] = dist.version
    # The pip frontend comes from the pinned Python image. No editable build tools may leak into this set.
    installed.pop("pip", None)
    if (platform.python_version() != reference["python_version"] or installed != expected
            or len(expected) != (206 if family == FORK else 203)):
        raise ValueError("OpenPI runtime package drift: " + str(sorted(installed.items() ^ expected.items())))
    return len(installed)


def load_reference(source, receipt):
    from local_platform.robocasa_execution import policy

    spec, _ = policy._specifications()
    policy._inventory(source, spec["files"], source=True)
    if sha256((source / "installation.json").read_bytes()).hexdigest() != receipt["receipt_sha256"]:
        raise ValueError("RoboCasa receipt differs from the verified original")
    policy._versions()
    if any(key == "openpi" or key.startswith(("openpi.", "openpi_client")) for key in sys.modules):
        raise ValueError("RoboCasa must start without preloaded OpenPI modules")
    sys.path[:0] = [str(source / "src"), str(source / "packages/openpi-client/src")]
    for name in ("openpi.transforms", "openpi.models.model", "openpi.models.pi0_config", "openpi.models.tokenizer",
                 "openpi.policies.policy", "openpi.policies.robocasa_policy", "openpi.shared.download",
                 "openpi.shared.normalize", "openpi_client.image_tools"):
        import_module(name)
    from openpi.models import pi0_config

    config = pi0_config.Pi0Config(**policy.MODEL_CONFIG)
    if not config.pi05 or config.action_horizon != policy.HORIZON:
        raise ValueError("RoboCasa model configuration changed")


def verify_modules(source):
    for name, module in list(sys.modules.items()):
        if name == "openpi" or name.startswith(("openpi.", "openpi_client")):
            filename = getattr(module, "__file__", None)
            locations = [filename] if filename else list(getattr(module, "__path__", ()))
            if not locations or any(not Path(p).resolve().is_relative_to(source) for p in locations):
                raise ValueError("Wrong inference source for " + name)


def main(family):
    root = Path.cwd()
    if (family not in {BASE, FORK} or (os.getuid(), os.getgid()) != (1000, 1000) or os.access(root, os.W_OK)
            or Path(sys.prefix) != root / ".runtimes/envs" / family or not sys.flags.isolated or not sys.dont_write_bytecode):
        raise ValueError("Expected the isolated OpenPI worker as the image user")
    os.environ.update(JAX_PLATFORMS="cpu", CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    specs = root / "config/runtime-specs"
    inventory = json.loads(Path("/opt/native-build/inventory.json").read_bytes())
    runtime, = inventory["runtimes"]
    lock = Path("/opt/native-build/locks") / (family + ".txt")
    pins = json.loads((specs / BASE / "openpi-products.lock.json").read_bytes())
    if (runtime["name"] != family or os.access(lock, os.W_OK)
            or not sha256(lock.read_bytes()).hexdigest() == runtime["lock_sha256"] == pins["runtime_lock_sha256"][family]):
        raise ValueError("OpenPI lock or runtime changed")
    subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "check"], check=True)
    count = packages(specs, family)
    sys.path.insert(0, str(root))
    source = root / ".runtimes/sources"
    if family == BASE:
        source /= "openpi-source"
        run_path(str(specs / BASE / "verify_runtime.py"))["main"]()
    else:
        source /= "openpi-robocasa-source"
        load_reference(source, inventory["openpi_fork"])
    verify_modules(source)
    import jax
    import torch
    from local_platform.rpc import policy_pb2_grpc

    if not policy_pb2_grpc.__file__ or torch.cuda.is_initialized() or any(d.platform != "cpu" for d in jax.devices()):
        raise ValueError("Unexpected RPC or device state")
    print(json.dumps(dict(runtime=family, packages=count, source=source.name, inference_imports=True,
                          weights_loaded=False, inference_verified=False, training_verified=False,
                          declaration_conflicts=inventory["openpi_declaration_conflicts"]), sort_keys=True))


if __name__ == "__main__":
    main(*sys.argv[1:])
