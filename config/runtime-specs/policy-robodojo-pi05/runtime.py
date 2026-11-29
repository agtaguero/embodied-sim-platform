"""Pin checks, offline schema verification, and the official Pi05 WS entrypoint."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request


SPEC = json.loads(Path(__file__).with_name("source.json").read_text())


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def audit(root: Path) -> Path:
    source = root / ".runtimes/sources/robodojo-source"
    for relative, revision in SPEC["source_revisions"].items():
        checkout = source / relative
        actual = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
        if actual != revision:
            raise RuntimeError(f"Source revision mismatch: {relative}: {actual}")
        scoped = [
            path if relative == "." else path.removeprefix(relative + "/")
            for path in SPEC["files_sha256"]
            if (relative == "." and not path.startswith("XPolicyLab/"))
            or (relative != "." and path.startswith(relative + "/"))
        ]
        # XPolicyLab also vendors unrelated policies with Git LFS assets. Only
        # inspect our complete import/source closure, avoiding LFS clean writes.
        changed = subprocess.check_output(
            ["git", "-C", str(checkout), "diff", "HEAD", "--name-only", "--ignore-submodules", "--", *scoped], text=True
        ).strip()
        if changed:
            raise RuntimeError(f"Tracked source changes are not admitted: {relative}: {changed}")
    for relative, expected in SPEC["files_sha256"].items():
        if digest(source / relative) != expected:
            raise RuntimeError(f"Source hash mismatch: {relative}")
    return source


def setup_paths(root: Path, source: Path) -> None:
    xpolicy = source / "XPolicyLab"
    openpi = xpolicy / "policy/Pi_05/openpi"
    sys.path[:0] = [str(source), str(xpolicy), str(openpi / "src"), str(openpi / "packages/openpi-client/src")]
    os.environ["OPENPI_DATA_HOME"] = str(root / ".models/robodojo-pi05-tokenizer/openpi")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_DATASETS_OFFLINE"] = "1"
    os.environ["WANDB_MODE"] = "disabled"


def tokenizer(root: Path, *, install: bool) -> Path:
    entry = SPEC["tokenizer"]
    target = root / ".models/robodojo-pi05-tokenizer/openpi/big_vision/paligemma_tokenizer.model"
    for path in (target, *target.parents):
        if path == root.parent:
            break
        if path.is_symlink():
            raise ValueError(f"Refusing tokenizer path through a symlink: {path}")
    if target.is_file():
        if digest(target) != entry["sha256"]:
            raise RuntimeError(f"Refusing mismatched tokenizer: {target}")
        return target
    if not install:
        raise FileNotFoundError(f"Run tokenizer/install first: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".download")
    if partial.exists():
        raise RuntimeError(f"Inspect interrupted tokenizer download before retrying: {partial}")
    # Cache is an optional installation input only. Execution never reads it.
    candidates = [root / ".models/pi05-libero/tokenizer/paligemma_tokenizer.model",
                  root / ".cache/robodojo-pi05/openpi/big_vision/paligemma_tokenizer.model"]
    existing = next((path for path in candidates if path.is_file()
                     and path.stat().st_size == entry["size"] and digest(path) == entry["sha256"]), None)
    if existing is not None:
        shutil.copyfile(existing, partial)
    else:
        with urllib.request.urlopen(entry["url"], timeout=60) as response, partial.open("xb") as output:
            shutil.copyfileobj(response, output)
    if partial.stat().st_size != entry["size"] or digest(partial) != entry["sha256"]:
        raise RuntimeError(f"Tokenizer download failed size/hash verification: {partial}")
    partial.rename(target)
    return target


def verify(root: Path, source: Path, seed=0) -> dict:
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError("The isolated policy environment must use Python 3.11")
    os.environ["JAX_PLATFORMS"] = "cpu"
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    setup_paths(root, source)
    tokenizer_path = bind_local_inputs(root)
    actual = {name: importlib.metadata.version(name) for name in SPEC["core_dependencies"]}
    if actual != SPEC["core_dependencies"]:
        raise RuntimeError(f"Runtime dependency mismatch: {actual}")
    import jax
    import numpy as np
    from openpi.policies import policy_config
    from openpi.training import config
    from openpi import transforms
    from XPolicyLab.policy.Pi_05.model import encode_obs
    from XPolicyLab.utils.process_data import pack_robot_state, unpack_robot_state
    from client_server.ws.model_client import WsModelClient
    from client_server.ws.model_server import PolicyServer
    from setup_policy_server import main as server_main

    cfg = config.get_config(SPEC["checkpoints"][str(seed)]["train_config_name"])
    assert cfg.model.pi05 and cfg.model.action_horizon == 50 and cfg.model.action_dim == 32
    assert cfg.model.max_token_len == 200 and not cfg.data.adapt_to_pi
    assert cfg.data.use_delta_joint_actions
    assert callable(policy_config.create_trained_policy) and callable(server_main) and WsModelClient and PolicyServer
    info = {"arm_dim": [6, 6], "ee_dim": [1, 1]}
    values = np.arange(14, dtype=np.float32) / 20
    state = unpack_robot_state(values, "joint", info, source_type="obs")
    obs = {"state": state, "instruction": "stack bowls", "vision": {
        name: {"color": np.full((480, 640, 3), index * 40, dtype=np.uint8)}
        for index, name in enumerate(("cam_head", "cam_left_wrist", "cam_right_wrist"), 1)
    }}
    np.testing.assert_array_equal(pack_robot_state(obs, "joint", info), values)
    encoded = encode_obs(obs, "joint", info)
    np.testing.assert_array_equal(encoded["state"], values)
    assert encoded["state"].dtype == np.float32 and encoded["prompt"] == "stack bowls"
    for index, name in enumerate(("cam_high", "cam_left_wrist", "cam_right_wrist"), 1):
        assert encoded["images"][name].shape == (3, 480, 640)
        assert encoded["images"][name].dtype == np.uint8
        assert np.all(encoded["images"][name] == index * 40)
    actions = unpack_robot_state(np.tile(values, (50, 1)), "joint", info)
    assert len(actions) == 50 and all(set(action) == set(state) for action in actions)
    # Constructing transforms verifies the real tokenizer/import closure, without
    # constructing a model or loading weights. Normalization is checkpoint-owned.
    data_cfg = cfg.data.create(cfg.assets_dirs, cfg.model)
    assert data_cfg.use_quantile_norm
    transformed = transforms.compose([
        *data_cfg.data_transforms.inputs, *data_cfg.model_transforms.inputs
    ])(encoded)
    assert transformed["state"].shape == (32,)
    assert transformed["tokenized_prompt"].shape == (200,)
    assert transformed["tokenized_prompt_mask"].shape == (200,)
    assert set(transformed["image"]) == {"base_0_rgb", "left_wrist_0_rgb", "right_wrist_0_rgb"}
    assert all(value.shape == (224, 224, 3) for value in transformed["image"].values())
    assert all(transformed["image_mask"].values())
    assert all(device.platform == "cpu" for device in jax.devices())
    return {
        "status": "runtime_imports_and_schema_verified", "source_revisions": SPEC["source_revisions"],
        "versions": actual, "python": sys.version, "devices": [str(device) for device in jax.devices()],
        "tokenizer_sha256": digest(tokenizer_path), "native_rgb_shape": [480, 640, 3],
        "state_dim": 14, "action_shape": [50, 14], "model_action_dim": 32,
        "input_source": "synthetic_schema_fixture", "weights_loaded": False,
        "checkpoint_seed": seed, "train_config_name": cfg.name,
        "model_inference_validated": False, "native_execution_validated": False,
    }


def bind_local_inputs(root: Path) -> Path:
    """Resolve the registered tokenizer without writing OpenPI cache metadata."""
    from openpi.shared import download

    fixed = tokenizer(root, install=False)

    def local_only(location, **_kwargs):
        if str(location) == "gs://big_vision/paligemma_tokenizer.model":
            return fixed
        if "://" in str(location):
            raise ValueError("Unregistered remote RoboDojo input")
        return Path(location).expanduser().resolve(strict=True)

    download.maybe_download = local_only
    return fixed


def serve(args, root: Path, source: Path) -> None:
    setup_paths(root, source)
    bind_local_inputs(root)
    checkpoint = args.checkpoint.expanduser().resolve()
    for required in ("params/_METADATA", "params/manifest.ocdbt", "assets/arx_x5_sim/norm_stats.json"):
        if not (checkpoint / required).is_file():
            raise FileNotFoundError(checkpoint / required)
    if (checkpoint / "model.safetensors").exists():
        raise RuntimeError("The admitted RoboDojo checkpoint uses Orbax/JAX, not a Torch override")
    assigned = os.environ.get("SIM_PLATFORM_ASSIGNED_GPU")
    if not assigned or os.environ.get("CUDA_VISIBLE_DEVICES") != assigned:
        raise RuntimeError("Policy execution requires the assigned GPU lease")
    os.environ["XLA_PYTHON_CLIENT_PREALLOCATE"] = "false"
    os.environ["JAX_PLATFORMS"] = "cuda"
    import yaml
    from setup_policy_server import main

    cfg = yaml.safe_load((source / "XPolicyLab/policy/Pi_05/deploy.yml").read_text())
    cfg.update({"model_path": str(checkpoint), "checkpoint_num": 59999, "bench_name": "RoboDojo",
                "task_name": args.task, "seed": args.seed, "env_cfg_type": "arx_x5", "action_type": "joint",
                "train_config_name": SPEC["checkpoints"][str(args.seed)]["train_config_name"],
                "action_dim": 14, "host": "127.0.0.1", "port": args.port, "protocol": "ws"})
    print(json.dumps({"event": "starting_official_policy_server", "checkpoint": str(checkpoint),
                      "task": args.task, "checkpoint_seed": args.seed, "train_config_name": cfg["train_config_name"],
                      "inference_rng_initial_seed": getattr(args, "policy_seed", None) or 0,
                      "episode_reset_rewinds_rng": False, "host": cfg["host"], "port": args.port}), flush=True)
    policy_seed = getattr(args, "policy_seed", None)
    if policy_seed is None:
        main(cfg)
        return
    # The pinned factory initializes _rng internally. Set it once at construction,
    # before the WS server admits any observations. Episode reset clears history.
    from openpi.policies import policy_config
    import jax
    original = policy_config.create_trained_policy
    def seeded_policy(*factory_args, **kwargs):
        policy = original(*factory_args, **kwargs)
        policy._rng = jax.random.key(policy_seed)
        return policy
    policy_config.create_trained_policy = seeded_policy
    try:
        main(cfg)
    finally:
        policy_config.create_trained_policy = original


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("audit", "tokenizer", "verify", "serve"))
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--task")
    parser.add_argument("--seed", type=int, default=0, choices=(0, 1, 2))
    parser.add_argument("--policy-seed", type=int, choices=(0, 1, 2))
    parser.add_argument("--port", type=int, default=6000)
    args = parser.parse_args()
    root = args.project_root.expanduser().resolve()
    source = audit(root)
    if args.action == "audit":
        print(json.dumps({"status": "pinned_source_verified", "source": str(source)}))
    elif args.action == "tokenizer":
        print(json.dumps({"status": "tokenizer_verified", "path": str(tokenizer(root, install=True))}))
    elif args.action == "verify":
        print(json.dumps(verify(root, source, args.seed), sort_keys=True))
    else:
        if args.checkpoint is None or not args.task:
            parser.error("serve requires --checkpoint and --task")
        serve(args, root, source)


if __name__ == "__main__":
    main()
