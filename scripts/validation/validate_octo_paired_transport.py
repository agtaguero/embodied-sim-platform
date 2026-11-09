"""Isolate local RPC semantics using one loaded Octo policy.

This diagnostic restores RNG only between its two branches. It does not change
production evaluation, establish cross-process determinism, or qualify scores.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.native_policy_rpc import Client, NativePolicy, encode, serve
from scripts.validation.validate_octo_policy_transport import compare, inputs, save, sequence


def paired_sequence(policy, manifest):
    initial_rng = policy.rng.copy()
    traces = {"direct": [], "rpc": []}

    def record(branch, method, *args):
        payload = json.dumps(encode([method, args]), sort_keys=True).encode()
        traces[branch].append({"method": method, "arguments_sha256": hashlib.sha256(payload).hexdigest()})
        return getattr(policy, method)(*args)

    direct = sequence(SimpleNamespace(**{
        name: partial(record, "direct", name) for name in ("reset", "step")}), manifest)
    direct_rng = np.asarray(policy.rng).copy()
    policy.rng = initial_rng.copy()
    ready = threading.Event()
    with tempfile.TemporaryDirectory(prefix="octo-paired-") as directory:
        endpoint = Path(directory) / "policy.sock"
        with ThreadPoolExecutor(max_workers=1) as executor:
            server = executor.submit(serve, endpoint, "paired-diagnostic", {
                name: partial(record, "rpc", name) for name in ("reset", "step")},
                ready=ready.set, timeout_seconds=30)
            if not ready.wait(30):
                if server.done():
                    server.result()
                raise TimeoutError("Paired diagnostic RPC did not become ready")
            client = Client(endpoint, "paired-diagnostic", timeout_seconds=30)
            try:
                rpc = sequence(NativePolicy(client), manifest)
            finally:
                client.close()
            server.result(timeout=30)
    return {"direct": direct, "rpc": rpc, "traces": traces,
            "differences": compare(direct, rpc),
            "initial_rng": np.asarray(initial_rng).tolist(),
            "direct_final_rng": direct_rng.tolist(), "rpc_final_rng": np.asarray(policy.rng).tolist(),
            "final_rng_equal": bool(np.array_equal(direct_rng, policy.rng)),
            "arguments_and_order_equal": traces["direct"] == traces["rpc"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", choices=("octo-small", "octo-base"), required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--input-directory", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 0 <= args.seed < 2**32:
        parser.error("seed must be a uint32 policy RNG")
    manifest = inputs(args.input_directory)
    args.output.mkdir(parents=True, exist_ok=False)
    from local_platform.vla.octo import load_policy
    policy = load_policy(ROOT, args.checkpoint, init_rng=args.seed)
    import jax
    if jax.default_backend() != "gpu":
        raise RuntimeError("This diagnostic requires the installed GPU policy runtime")
    result = paired_sequence(policy, manifest)
    passed = not result["differences"] and result["final_rng_equal"] and result["arguments_and_order_equal"]
    save(args.output / "outputs.json", result)
    summary = {"status": "paired_transport_passed" if passed else "paired_transport_mismatch",
               "checkpoint": args.checkpoint, "seed": args.seed, "inputs": manifest,
               "calls_per_path": len(result["direct"]), "same_loaded_model": True,
               "rng_restore_scope": "between_diagnostic_branches_only",
               "differences": result["differences"], "final_rng_equal": result["final_rng_equal"],
               "arguments_and_order_equal": result["arguments_and_order_equal"],
               "cross_process_repeatability_validated": False, "native_execution_validated": False,
               "official_score_comparable": False,
               "python": sys.executable, "devices": [str(device) for device in jax.devices()],
               "implementation": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
                   "config/runtime-specs/policy-octo/source.json", "config/runtime-specs/policy-octo/requirements.lock",
                   "local_platform/vla/octo.py", "local_platform/native_policy_rpc.py",
                   "scripts/validation/validate_octo_policy_transport.py")},
               "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               "outputs_sha256": hashlib.sha256((args.output / "outputs.json").read_bytes()).hexdigest()}
    save(args.output / "summary.json", summary)
    print(json.dumps(summary, indent=2))
    if not passed:
        raise AssertionError("Paired policy transport differs; see retained evidence")


if __name__ == "__main__":
    main()
