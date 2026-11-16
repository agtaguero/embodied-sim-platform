"""Isolated native generation and bounded CPU import entry points."""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import traceback

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def code_identity():
    from local_platform.generation.identity import worker_code_identity
    return worker_code_identity(Path(__file__).resolve().parents[2])


def verify_provider(spec):
    from local_platform.generation.provider_registry import code_identity as provider_identity
    if spec["execution"].get("code_sha256") != provider_identity(spec["recipe"]["provider"]):
        raise ValueError("Selected generation provider changed; create a new plan")


def emit(kind, **fields):
    print(json.dumps(dict(fields, type=kind), ensure_ascii=False, allow_nan=False), flush=True)


def verify_runtime(spec):
    fixed = spec["execution"]
    if fixed.get("python") != sys.executable:
        raise ValueError("Generation interpreter differs from its frozen plan")
    if fixed.get("python_version") and fixed["python_version"] != sys.version.split()[0]:
        raise ValueError("Generation Python version differs from its frozen plan")
    for package, expected in fixed.get("versions", {}).items():
        if importlib.metadata.version(package) != expected:
            raise ValueError("Generation runtime package changed: " + package)
    if fixed.get("native_source_sha256"):
        distribution = importlib.metadata.distribution("mani-skill")
        hashes = {}
        for entry in distribution.files or []:
            if str(entry).startswith("mani_skill/") and str(entry).endswith(".py"):
                path = distribution.locate_file(entry)
                if path.is_file():
                    hashes[str(entry)] = hashlib.sha256(path.read_bytes()).hexdigest()
        actual = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        if not hashes or actual != fixed["native_source_sha256"]:
            raise ValueError("Installed ManiSkill source differs from its frozen generation plan")
    if spec.get("worker_code_sha256") != code_identity():
        raise ValueError("Generation implementation changed; create a new plan")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--import-archive", type=Path)
    parser.add_argument("--max-bytes", type=int, default=512 * 1024**2)
    args = parser.parse_args()
    if sys.platform == "linux":
        import ctypes
        import signal
        parent = os.getppid()
        if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or parent != os.getppid():
            raise RuntimeError("Could not bind worker lifetime to control service")
    from local_platform.data_assets.dataset import atomic_json, digest, read_json, unpack_dataset
    if args.import_archive:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
        # Include interpreter/NumPy address-space overhead plus bounded arrays.
        limit = max(3 * 1024**3, args.max_bytes * 4)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        unpack_dataset(args.import_archive, args.output_dir, max_bytes=args.max_bytes)
        emit("import_validated")
        return
    spec = read_json(args.spec)
    if spec.get("sha256") != digest({k: v for k, v in spec.items() if k not in {"sha256", "resume", "runtime_job_id"}}):
        raise ValueError("Generation plan checksum differs")
    verify_runtime(spec)
    verify_provider(spec)
    from local_platform.generation.provider_registry import load_provider, resource_mode
    from local_platform.native.allocated_resources import configure_worker
    configure_worker("sapien" if resource_mode(spec["recipe"]["provider"]) == "gpu" else None)
    module = load_provider(spec["recipe"]["provider"])
    args.output_dir.mkdir(parents=True, exist_ok=True)
    result = module.generate(spec, args.output_dir, emit)
    if not isinstance(result, dict) or not isinstance(result.get("candidates"), list):
        raise ValueError("Provider did not return a candidate report")
    atomic_json(args.output_dir / "provider-result.json", result)
    emit("complete", candidates=len(result["candidates"]), stopped_reason=result.get("stopped_reason"))


if __name__ == "__main__":
    try:
        main()
    except BaseException as exc:
        emit("error", message=str(exc))
        traceback.print_exc()
        raise SystemExit(1)
