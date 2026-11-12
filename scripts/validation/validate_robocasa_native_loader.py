"""Load the original RoboCasa factory function body on CPU, without inference.

The full upstream module cannot import with its pinned NumPy dependency pair.
This diagnostic compiles the whole unchanged factory body, using real upstream
modules and checkpoint normalization instead of training-dataset acquisition.
It verifies independent weight construction, not full-module import, GPU output
parity, native evaluator equivalence or an official score.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts/QA"))

from _pi05_common import official_functions, sha256
from validate_robocasa_policy_parity import original_configuration


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if os.environ.get("CUDA_VISIBLE_DEVICES") != "" or os.environ.get("JAX_PLATFORMS") != "cpu":
        raise ValueError("Run this diagnostic with CUDA hidden and JAX_PLATFORMS=cpu")
    args.output.mkdir(parents=True, exist_ok=False)

    from local_platform.robocasa_execution.policy import validate_pi05_binding

    binding = json.loads(args.binding.read_text())
    verified = validate_pi05_binding(binding)
    print("Frozen source, checkpoint, normalization and runtime verified", flush=True)
    source = verified["source"]
    sys.path[:0] = [str(source / "src"), str(source / "packages/openpi-client/src")]

    # Use the upstream downloader's real local-cache branch; no download monkeypatch.
    cache = args.output / "openpi-cache"
    token = cache / "big_vision/paligemma_tokenizer.model"
    token.parent.mkdir(parents=True)
    shutil.copyfile(verified["tokenizer"], token)
    if sha256(token) != binding["tokenizer_sha256"]:
        raise ValueError("Diagnostic tokenizer copy differs from the frozen source")
    os.environ["OPENPI_DATA_HOME"] = str(cache.resolve())

    import jax
    import jax.numpy as jnp
    import numpy as np
    from flax import nnx
    from openpi import transforms
    from openpi.models import model
    from openpi.policies import policy
    from openpi.shared import download, normalize

    devices = jax.devices()
    if any(device.platform != "cpu" for device in devices):
        raise ValueError("Unexpected non-CPU device in the diagnostic")
    train_config, _, sources = original_configuration(binding)
    namespace = {"__name__": __name__, "logging": logging, "os": os,
                 "jnp": jnp, "_model": model, "_policy": policy,
                 "download": download, "transforms": transforms, "_normalize": normalize}
    official_functions(sources[1], {"create_trained_policy"}, namespace)
    started = time.monotonic()
    with jax.default_device(devices[0]):
        native = namespace["create_trained_policy"](train_config, verified["checkpoint"])
    seconds = time.monotonic() - started
    print(json.dumps({"factory_loaded_seconds": seconds}), flush=True)

    # Persist compact fingerprints, never another checkpoint or parameter arrays.
    parameters = nnx.state(native._model, nnx.Param).to_pure_dict()
    leaves, _ = jax.tree_util.tree_flatten_with_path(parameters)
    rows = []
    for path, value in leaves:
        array = np.ascontiguousarray(np.asarray(value))
        rows.append({"path": jax.tree_util.keystr(path), "shape": list(array.shape),
                     "dtype": str(array.dtype), "elements": int(array.size), "bytes": int(array.nbytes),
                     "sha256": hashlib.sha256(memoryview(array.view(np.uint8))).hexdigest()})
    if not rows:
        raise ValueError("Original factory returned no model parameters")
    parameter_path = args.output / "parameters.json"
    parameter_path.write_text(json.dumps(rows, indent=2) + "\n")
    rng = np.asarray(jax.random.key_data(native._rng)).tolist()
    if rng != [0, 0]:
        raise ValueError("Factory RNG was consumed before inference")
    report = {
        "schema": "robocasa-native-factory-body-load.v1", "status": "loaded_cpu_without_inference",
        "scope": __doc__, "binding_sha256": sha256(args.binding), "script_sha256": sha256(Path(__file__)),
        "configuration_helper_sha256": sha256(Path(__file__).with_name("validate_robocasa_policy_parity.py")),
        "sources": {str(path.relative_to(ROOT)): sha256(path) for path in sources},
        "checkpoint_revision": binding["checkpoint_revision"], "source_revision": binding["source_revision"],
        "norm_stats_sha256": binding["norm_stats_sha256"], "tokenizer_sha256": sha256(token),
        "device": str(devices[0]), "factory_seconds": seconds, "parameter_leaves": len(rows),
        "parameter_elements": sum(row["elements"] for row in rows),
        "parameter_bytes": sum(row["bytes"] for row in rows), "parameters_sha256": sha256(parameter_path),
        "initial_rng": rng, "model_loads": 1, "real_forwards": 0,
        "training_dataset_metadata": "Checkpoint norm stats supplied to original data-config base; training data paths omitted.",
        "factory_body_weight_loading_verified": True, "full_upstream_module_import_verified": False,
        "gpu_output_parity_verified": False, "official_evaluation_verified": False,
    }
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
