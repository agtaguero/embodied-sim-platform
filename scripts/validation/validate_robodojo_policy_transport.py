"""Compare real Pi05 inference through original direct and WebSocket calls.

The three-camera input is a synthetic fixture, not a RoboDojo observation.
This validates transport and reset sequencing only, never native task success.
The coordinator verifies the fixed checkpoint once and starts two fresh,
sequential policy processes so their native RNG streams begin identically.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time


def runtime_module(root):
    path = root / "config/runtime-specs/policy-robodojo-pi05/runtime.py"
    spec = importlib.util.spec_from_file_location("robodojo_policy_runtime", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture():
    import numpy as np
    from XPolicyLab.utils.process_data import unpack_robot_state

    info = {"arm_dim": [6, 6], "ee_dim": [1, 1]}
    state = np.arange(14, dtype=np.float32) / 20
    y, x, c = np.indices((480, 640, 3))
    images = {
        name: {"color": ((x + 2 * y + 29 * c + index * 40) % 256).astype(np.uint8)}
        for index, name in enumerate(("cam_head", "cam_left_wrist", "cam_right_wrist"), 1)
    }
    fixture_sha = hashlib.sha256(state.tobytes() + b"".join(
        camera["color"].tobytes() for camera in images.values()
    )).hexdigest()
    obs = {"state": unpack_robot_state(state, "joint", info),
           "vision": images, "instruction": "stack bowls", "env_idx": 0}
    return obs, info, fixture_sha


def wire_fixture():
    import numpy as np
    from client_server.ws.protocol.codec import decode_frame, encode_frame
    from XPolicyLab.policy.Pi_05.model import encode_obs
    from XPolicyLab.utils.process_data import decode_obs_images

    obs, info, fixture_sha = fixture()
    transported = decode_obs_images(decode_frame(encode_frame({"obs": [obs]}))["obs"])[0]
    before, after = [encode_obs(value, "joint", info) for value in (obs, transported)]
    np.testing.assert_array_equal(before["state"], after["state"])
    assert before["state"].dtype == after["state"].dtype
    assert before["prompt"] == after["prompt"] == "stack bowls"
    for name, expected in before["images"].items():
        actual = after["images"][name]
        assert expected.dtype == actual.dtype == np.uint8
        np.testing.assert_array_equal(expected, actual)
    return {"status": "native_wire_input_fixture_passed", "fixture_sha256": fixture_sha,
            "input_source": "synthetic_three_camera_and_joint_state_fixture",
            "cameras": {key: list(value.shape) for key, value in before["images"].items()},
            "state_shape": list(before["state"].shape), "weights_loaded": False,
            "model_inference_validated": False, "native_execution_validated": False}


def sequence(call):
    import numpy as np
    from XPolicyLab.utils.process_data import pack_robot_state

    obs, info, fixture_sha = fixture()
    outputs, seconds = [], []
    for index in range(3):
        # Calls 0 and 2 have an episode reset; the native RNG still advances.
        if index in (0, 2):
            call("reset", None)
        call("update_obs_batch", [obs])
        started = time.monotonic()
        result = call("get_action_batch", [0])
        seconds.append(time.monotonic() - started)
        if len(result) != 1 or len(result[0]) != 50:
            raise ValueError("Native batch/chunk dimensions differ from 1 x 50")
        actions = np.stack([pack_robot_state({"state": item}, "joint", info) for item in result[0]])
        if actions.shape != (50, 14) or not np.isfinite(actions).all():
            raise ValueError("Invalid native dual-arm action chunk")
        outputs.append(actions.tolist())
        print(json.dumps({"call": index, "seconds": seconds[-1], "shape": list(actions.shape)}), flush=True)
    return {"fixture_sha256": fixture_sha, "actions": outputs, "inference_seconds": seconds}


async def websocket_sequence(model):
    from client_server.ws.model_client import WsModelClient
    from client_server.ws.model_server import PolicyServer, PolicyServerConfig

    server = PolicyServer(model, PolicyServerConfig(host="127.0.0.1", port=0))
    await server.start()

    def client_sequence():
        client = WsModelClient(url=server.url, evaluation_id="policy-transport-fixture",
                               trial_id="synthetic-sequence", request_timeout_s=600,
                               max_connect_attempts=1, max_connect_seconds=10)
        try:
            return sequence(lambda name, obs: client.call(name, obs))
        finally:
            client.close()

    try:
        return await asyncio.to_thread(client_sequence)
    finally:
        await server.stop()


def direct_sequence(model):
    def call(name, obs):
        method = getattr(model, name)
        return method() if obs is None else method(obs)
    return sequence(call)


def paired_sequence(model):
    """Isolate the wire path from independent XLA compilation differences.

    Only this diagnostic restores the RNG between two experimental branches.
    Neither the native Model.reset nor the production policy is modified.
    """
    import jax
    import numpy as np

    initial_rng = model.policy._rng
    direct = direct_sequence(model)
    direct_final_rng = np.asarray(jax.random.key_data(model.policy._rng))
    model.policy._rng = initial_rng
    websocket = asyncio.run(websocket_sequence(model))
    websocket_final_rng = np.asarray(jax.random.key_data(model.policy._rng))
    a, b = np.asarray(direct['actions']), np.asarray(websocket['actions'])
    if direct['fixture_sha256'] != websocket['fixture_sha256']:
        raise ValueError('Paired branches received different input fixtures')
    return {'fixture_sha256': direct['fixture_sha256'], 'direct': direct, 'websocket': websocket,
            'same_loaded_model': True, 'rng_restore_scope': 'between_diagnostic_branches_only',
            'initial_rng': np.asarray(jax.random.key_data(initial_rng)).tolist(),
            'final_rng_equal': bool(np.array_equal(direct_final_rng, websocket_final_rng)),
            'direct_final_rng': direct_final_rng.tolist(), 'websocket_final_rng': websocket_final_rng.tolist(),
            'exact_outputs': bool(np.array_equal(a, b)), 'max_absolute_difference': float(np.max(np.abs(a - b))),
            'unequal_elements': int(np.count_nonzero(a != b)), 'shape': list(a.shape),
            'reset_rewinds_rng': bool(np.array_equal(a[0], a[2]))}


def child(root, mode, seed=0):
    sys.path.insert(0, str(root))
    from local_platform.native.allocated_resources import configure_worker
    if mode != 'wire' and configure_worker() is None:
        raise RuntimeError('Policy validation requires its coordinator GPU lease')
    runtime = runtime_module(root)
    source = runtime.audit(root)
    runtime.setup_paths(root, source)
    runtime.tokenizer(root, install=False)
    os.environ["JAX_PLATFORMS"] = "cpu" if mode == "wire" else "cuda"
    os.environ["XLA_PYTHON_CLIENT_PREALLOCATE"] = "false"
    if mode == "wire":
        return wire_fixture()
    import jax
    import yaml
    from XPolicyLab.policy.Pi_05.model import Model

    checkpoint = runtime.SPEC["checkpoints"][str(seed)]
    cfg = yaml.safe_load((source / "XPolicyLab/policy/Pi_05/deploy.yml").read_text())
    cfg.update({"model_path": str(root / f".models/robodojo-pi05-seed{seed}" / checkpoint["revision"] / checkpoint["path"]),
                "checkpoint_num": 59999, "bench_name": "RoboDojo", "task_name": "stack_bowls",
                "seed": seed, "train_config_name": checkpoint["train_config_name"], "env_cfg_type": "arx_x5", "action_type": "joint", "action_dim": 14})
    model = Model(cfg)
    if mode == 'paired':
        result = paired_sequence(model)
    elif mode == 'direct':
        result = direct_sequence(model)
    else:
        result = asyncio.run(websocket_sequence(model))
    return {**result, "mode": mode, "devices": [str(device) for device in jax.devices()],
            "python": sys.version, "checkpoint_seed": seed, "train_config_name": checkpoint["train_config_name"],
            "source_revisions": runtime.SPEC["source_revisions"]}


def validate(root, output, gpu=None, *, paired=False, seed=0, cpu_threads=None):
    sys.path.insert(0, str(root))
    from scripts.validation.resource_pool import diagnostic_lease
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    with diagnostic_lease(output/'capacity', 'robodojo_transport', mode='gpu', gpu=gpu,
                          cpu_threads=cpu_threads) as lease:
        return _validate(root, output, lease, paired=paired, seed=seed)


def _validate(root, output, lease, *, paired, seed):
    sys.path.insert(0, str(root))
    from local_platform.robodojo.artifacts import verify_installation
    from local_platform.native.processes import OwnedProcesses
    import numpy as np

    runtime = runtime_module(root)
    runtime.audit(root)
    revision = runtime.SPEC["checkpoints"][str(seed)]["revision"]
    checkpoint = verify_installation(root / f".models/robodojo-pi05-seed{seed}" / revision, f"pi05-seed{seed}")
    environment = lease.child_environment({**os.environ, "PYTHONNOUSERSITE": "1", "PYTHONPATH":str(root)})
    reports = []
    for mode in (("paired",) if paired else ("direct", "websocket")):
        report_path = output / f"{mode}.json"
        command = [str(root / ".runtimes/envs/policy-robodojo-pi05/bin/python"), str(Path(__file__).resolve()),
                   "--project-root", str(root), "--seed", str(seed), "--mode", mode, "--output", str(report_path)]
        with OwnedProcesses(output/f'{mode}-processes.json') as owner, (output / f"{mode}.log").open("x") as log:
            process=owner.start(command,cwd=root,env=environment,stdout=log,pass_fds=lease.pass_fds)
            if process.wait(timeout=900) != 0:
                raise RuntimeError('Policy transport child failed; inspect its log')
        reports.append(json.loads(report_path.read_text()))
    if paired:
        result = reports[0]
        passed = result['exact_outputs'] and result['final_rng_equal'] and not result['reset_rewinds_rng']
        report = {key: value for key, value in result.items() if key not in {'direct', 'websocket'}}
        report.update(status='same_model_transport_passed' if passed else 'same_model_transport_mismatch',
                      checkpoint_sha256=checkpoint['sha256'],
                      input_source='synthetic_three_camera_and_joint_state_fixture',
                      native_execution_validated=False, official_score_comparable=False,
                      cross_process_bitwise_reproducibility_established=False,
                      script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                      files={name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                             for name in ('paired.json', 'paired.log')})
        (output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
        if not passed:
            raise ValueError('Same-model transport comparison failed; see summary.json')
        return report
    direct, websocket = reports
    if direct["fixture_sha256"] != websocket["fixture_sha256"]:
        raise ValueError("Direct and WebSocket inputs differ")
    a, b = np.asarray(direct["actions"]), np.asarray(websocket["actions"])
    if np.array_equal(a[0], a[2]):
        raise ValueError("Reset unexpectedly reproduced the initial RNG output")
    exact = bool(np.array_equal(a, b))
    report = {"status": "policy_transport_fixture_passed" if exact else "cross_process_output_mismatch",
              "checkpoint_sha256": checkpoint["sha256"], "checkpoint_seed": seed,
              "source_revisions": direct["source_revisions"], "fixture_sha256": direct["fixture_sha256"],
              "input_source": "synthetic_three_camera_and_joint_state_fixture", "shape": list(a.shape),
              "max_absolute_difference": float(np.max(np.abs(a - b))),
              "unequal_elements": int(np.count_nonzero(a != b)),
              "reset_rewinds_rng": False, "model_inference_validated": True,
              "native_execution_validated": False, "official_score_comparable": False,
              "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "files": {name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                        for name in ("direct.json", "websocket.json", "direct.log", "websocket.log")}}
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    # Preserve a readable failed comparison too. A mismatch does not identify
    # its cause: repeat the direct path before attributing it to transport.
    np.testing.assert_allclose(a, b, rtol=0, atol=0)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu",help="Optional visible GPU index or UUID; default selects from the pool")
    parser.add_argument("--cpu-threads",type=int,help="Optional per-task CPU budget; default follows the pool")
    parser.add_argument("--seed", type=int, choices=(0, 1, 2), default=0)
    parser.add_argument("--mode", choices=("direct", "websocket", "wire", "paired"))
    parser.add_argument("--paired", action="store_true", help="Compare native calls using the same loaded model; diagnostic RNG branch restore only")
    args = parser.parse_args()
    root = args.project_root.resolve(strict=True)
    if args.mode:
        if args.mode=='wire':
            sys.path.insert(0,str(root))
            from scripts.validation.resource_pool import diagnostic_lease
            with diagnostic_lease(args.output.with_suffix('.capacity'),'robodojo_wire',mode='cpu_shared',
                                  cpu_threads=args.cpu_threads) as lease:
                os.environ.update(lease.child_environment())
                result = child(root, args.mode, args.seed)
        else:
            result = child(root, args.mode, args.seed)
        with args.output.open("x") as stream:
            json.dump(result, stream, indent=2)
    else:
        print(json.dumps(validate(root, args.output, args.gpu, paired=args.paired, seed=args.seed,
                                  cpu_threads=args.cpu_threads), indent=2))
