"""Bounded, non-GPU RoboTwin installation identity; not native acceptance."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import signal
from copy import deepcopy
from unittest.mock import patch

from .assets import AssetBatch

MAX_IDENTITY_BYTES = 2 * 1024**2
BATCH_TIMEOUT_SECONDS = 900
MAX_BATCH_BYTES = 64 * 1024**2


def runtime_identity(source_path, task_id, difficulty, *, protocol_id=None, asset_snapshot=None):
    from .native import inspect_runtime
    options = {"protocol_id": protocol_id} if protocol_id is not None else {}
    if asset_snapshot is not None:
        options["asset_snapshot"] = asset_snapshot
    identity = inspect_runtime(source_path, task_id, difficulty, **options)[2]
    if len(json.dumps(identity, ensure_ascii=False).encode()) > MAX_IDENTITY_BYTES:
        raise ValueError("RoboTwin installation identity exceeds 2 MiB")
    return identity


def batch_identity(source_path, configurations, *, protocol_id=None):
    """One process snapshot, sharing hashes/metadata without caching across runs."""
    if (not isinstance(configurations, list) or not 1 <= len(configurations) <= 1000 or
            any(not isinstance(item, dict) or set(item) != {"task_id", "difficulty"} for item in configurations)):
        raise ValueError("Probe batch requires 1..1000 task/difficulty pairs")
    from . import native
    from ..runners import robotwin
    hashes, snapshots = {}, {}
    assets = AssetBatch()
    original_sha, source_identity = native._sha, robotwin.source_identity
    distributions = native.importlib.metadata.distributions
    packages = tuple(distributions())
    versions = {dist.metadata["Name"].lower(): dist.version for dist in packages}
    source = source_identity(source_path)

    def stamp(path):
        value = path.stat()
        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)

    def cached_sha(path):
        path = Path(path)
        if path not in hashes:
            before = stamp(path)
            hashes[path] = original_sha(path)
            if before != stamp(path):
                raise ValueError("Installation changed during identity probe")
            snapshots[path] = before
        elif snapshots[path] != stamp(path):
            raise ValueError("Installation changed during identity probe")
        return hashes[path]

    def cached_source(path):
        if Path(path).resolve() != Path(source["source_path"]):
            raise ValueError("Probe batch source path changed")
        return deepcopy(source)

    with (patch.object(native, "_sha", cached_sha),
          patch.object(robotwin, "source_identity", cached_source),
          patch.object(native.importlib.metadata, "distributions", lambda: packages)):
        options = {"protocol_id": protocol_id} if protocol_id is not None else {}
        items = [runtime_identity(source_path, item["task_id"], item["difficulty"],
                                  asset_snapshot=assets.get(source_path, item["difficulty"]), **options)
                 for item in configurations]
    assets.check()
    if (any(stamp(path) != expected for path, expected in snapshots.items()) or
            source_identity(source_path) != source or
            {dist.metadata["Name"].lower(): dist.version for dist in distributions()} != versions):
        raise ValueError("Installation changed before identity snapshot completed")
    result = {"items": items}
    if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_BATCH_BYTES:
        raise ValueError("Runtime identity batch exceeds 64 MiB")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source")
    parser.add_argument("--task")
    parser.add_argument("--difficulty", choices=("easy", "hard"))
    parser.add_argument("--batch", type=Path)
    parser.add_argument("--protocol", choices=("robotwin-easy-hard.v2", "robotwin-serial-native.v4"))
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)
    limit = BATCH_TIMEOUT_SECONDS if args.batch else 120
    if not 1 <= args.timeout <= limit:
        parser.error(f"timeout must be in [1,{limit}] seconds")
    if args.batch and any((args.source, args.task, args.difficulty)):
        parser.error("batch and single-configuration probe arguments are exclusive")
    if not args.batch and not all((args.source, args.task, args.difficulty)):
        parser.error("single probe requires source, task and difficulty")

    def expired(*_):
        raise TimeoutError("RoboTwin installation probe exceeded its time budget")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(args.timeout)
    try:
        if args.batch:
            if not args.batch.is_absolute() or args.batch.resolve() != args.batch or args.batch.stat().st_size > 256 * 1024:
                raise ValueError("Probe batch input must be a bounded canonical absolute JSON file")
            batch = json.loads(args.batch.read_text())
            if set(batch) != {"source_path", "configurations"}:
                raise ValueError("Invalid runtime probe batch")
            identity = batch_identity(batch["source_path"], batch["configurations"], protocol_id=args.protocol)
        else:
            identity = runtime_identity(args.source, args.task, args.difficulty, protocol_id=args.protocol)
        print(json.dumps(identity,
                         ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
