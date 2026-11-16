"""Load Simpler's pinned Octo policy in an independent policy interpreter.

The original OctoInference owns resizing, RNG, history, action ensembling and
gripper conversion. Only the simulator-registering package initializer is
omitted here; the policy and its dependency modules execute unchanged.
"""
from __future__ import annotations

import importlib
import importlib.machinery
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType

from local_platform.native.artifacts import safe_target, verify_file
from local_platform.native.environment import allowed_environment


def verify_source(source: Path, revision: str):
    source = source.resolve(strict=True)
    actual = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True, timeout=30, env=allowed_environment()).strip()
    dirty = subprocess.check_output(
        ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=normal"],
        text=True, timeout=30, env=allowed_environment()).strip()
    if actual != revision or dirty:
        raise ValueError(f"Octo requires clean pinned source at {source}")


def expose_policy_source(source: Path, revision: str):
    source = source.resolve(strict=True)
    verify_source(source, revision)
    directory = source / "simpler_env"
    if "simpler_env" in sys.modules:
        raise RuntimeError("Load the Octo policy in a fresh interpreter without Simpler imports")
    package = ModuleType("simpler_env")
    package.__file__ = str(directory / "__init__.py")
    package.__package__ = "simpler_env"
    package.__path__ = [str(directory)]
    package.__spec__ = importlib.machinery.ModuleSpec("simpler_env", loader=None, is_package=True)
    package.__spec__.submodule_search_locations = package.__path__
    sys.modules["simpler_env"] = package


def configure_offline_tokenizer(cache: Path, revision: str):
    """Use a dedicated immutable alias for the upstream literal 't5-base'."""
    cache = cache.resolve(strict=True)
    reference = cache / "models--t5-base/refs/main"
    if reference.read_text() != revision:
        raise ValueError("Octo tokenizer cache revision differs")
    for name in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "TRANSFORMERS_CACHE"):
        os.environ[name] = str(cache)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def load_policy(project: Path, checkpoint_id: str, *, init_rng: int, policy_setup="widowx_bridge"):
    project = project.resolve(strict=True)
    specification = json.loads((project / "config/runtime-specs/policy-octo/source.json").read_text())
    candidates = {row["id"]: row for row in specification["checkpoints"]}
    checkpoint = candidates[checkpoint_id]
    if policy_setup != "widowx_bridge":
        raise ValueError("Only the pinned WidowX Bridge protocol is currently registered")
    verify_source(project / specification["source_directory"], specification["revision"])
    checkpoint_root = safe_target(project, f".models/octo/{checkpoint_id}/{checkpoint['revision']}")
    for item in checkpoint["files"]:
        expected = {**item}
        if "sha256" in expected:
            expected["lfs_sha256"] = expected.pop("sha256")
        verify_file(safe_target(checkpoint_root, item["path"]), expected)
    tokenizer = specification["tokenizer"]
    snapshot = safe_target(project,
        f".models/octo/tokenizer-runtime/models--t5-base/snapshots/{tokenizer['revision']}")
    for item in tokenizer["files"]:
        verify_file(safe_target(snapshot, item["path"]), item)
    configure_offline_tokenizer(
        project / ".models/octo/tokenizer-runtime", specification["tokenizer"]["revision"])
    os.environ["XLA_PYTHON_CLIENT_PREALLOCATE"] = "false"
    expose_policy_source(project / ".runtimes/sources/simpler-source",
                         specification["native_policy"]["revision"])
    # Match native main_inference.py's TensorFlow allocation limit before JAX loads.
    import tensorflow as tf
    devices = tf.config.list_physical_devices("GPU")
    if devices:
        tf.config.set_logical_device_configuration(
            devices[0], [tf.config.LogicalDeviceConfiguration(memory_limit=3072)])
    from octo.model.octo_model import OctoModel
    module = importlib.import_module("octo.model.octo_model")
    expected_module = project / specification["source_directory"] / "octo/model/octo_model.py"
    if Path(module.__file__).resolve() != expected_module:
        raise ValueError("Octo imported outside its pinned source directory")
    native = importlib.import_module("simpler_env.policies.octo.octo_model")
    model = OctoModel.load_pretrained(str(checkpoint_root))
    return native.OctoInference(model=model, policy_setup=policy_setup, init_rng=init_rng)
