"""Verified local installation records for the interactive RoboTwin plan check."""
import argparse
import errno
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import tempfile

from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.generation import robotwin_generation_assets as assets
from local_platform.native.input_identity import file_identity
from local_platform.robotwin_execution import native
from local_platform.robotwin_execution.probe import batch_identity
from local_platform.runners import robotwin
from .contract import PROTOCOL_ID

ROOT = Path(__file__).resolve().parents[2]


def _signatures(source, difficulties):
    # The full probe binds these versions, source bytes, archive markers and asset trees.
    protocol = get_protocol(PROTOCOL_ID)
    common = {
        "source": robotwin.source_identity(source),
        "python": [sys.executable, sys.version.split()[0], file_identity(Path(sys.executable).resolve())],
        "packages": {d.metadata["Name"].lower(): d.version for d in importlib.metadata.distributions()},
        "code": {name: file_identity(ROOT / name) for name in native.platform_sources()},
        "protocol": [protocol["sha256"], file_identity(ROOT / f"config/evaluation-protocols/{PROTOCOL_ID}.json")],
        "protocol_sources": {row["path"]: file_identity(source / row["path"]) for row in protocol["sources"][0]["files"]},
        "asset_receipt": file_identity(source / "assets/runtime-assets.json"),
    }
    keys = {}
    for difficulty in difficulties:
        variant = {"easy": "clean", "hard": "randomized"}[difficulty]
        archives = ["embodiments", "objects"] + (["background_texture"] if difficulty == "hard" else [])
        markers = {name: (source / "assets" / (name + ".zip.revision")).read_bytes().hex()
                   for name in archives if (source / "assets" / (name + ".zip.revision")).exists()}
        keys[difficulty] = digest([common, markers, assets._snapshot(source, variant)])
    return keys


def _load(path, key, pair):
    try:
        if not path.is_file() or path.is_symlink():
            return None
        with path.open("rb") as stream:
            raw = stream.read(2 * 1024**2 + 1)
    except (FileNotFoundError, PermissionError):
        return None
    if len(raw) > 2 * 1024**2:
        return None
    try:
        record = json.loads(raw)
        item = record["identity"]
        if (record["inputs"] == key and (item["task_id"], item["difficulty"]) == pair
                and record["sha256"] == digest([key, item])):
            return item
    except (KeyError, TypeError, ValueError):
        pass
    return None


def _publish(path, key, item):
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"inputs": key, "identity": item, "sha256": digest([key, item])}
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w")
    pending = Path(stream.name)
    try:
        with stream:
            json.dump(record, stream, separators=(",", ":"), allow_nan=False)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def prepare(source, configurations, directory, *, installing=False):
    source = Path(source).resolve(strict=True)
    protocol = get_protocol(PROTOCOL_ID)
    allowed = {(row["task_id"], row["groups"]["difficulty"]) for row in protocol["configurations"]}
    selection = [(row["task_id"], row["difficulty"]) for row in configurations]
    if not selection or len(set(selection)) != len(selection) or not set(selection) <= allowed:
        raise ValueError("Unknown or duplicate RoboTwin task or difficulty")
    difficulties = {difficulty for _, difficulty in selection}
    keys = _signatures(source, difficulties)
    paths = {(task, difficulty): directory / difficulty / (task + ".json") for task, difficulty in selection}
    records = {pair: _load(path, keys[pair[1]], pair) for pair, path in paths.items()}
    missing = [pair for pair in selection if records[pair] is None]
    if missing:
        request = [{"task_id": task, "difficulty": difficulty} for task, difficulty in missing]
        checked = batch_identity(str(source), request, protocol_id=PROTOCOL_ID)["items"]
        if len(checked) != len(missing) or _signatures(source, difficulties) != keys:
            raise ValueError("RoboTwin installation changed while preparing its native inputs")
        for pair, item in zip(missing, checked):
            if (item["task_id"], item["difficulty"]) != pair:
                raise ValueError("RoboTwin probe returned a different task or difficulty")
            # Renderer selection belongs to the current process and is checked again at launch.
            records[pair] = {k: v for k, v in item.items() if k != "renderer_environment"}
        try:
            for pair in missing:
                _publish(paths[pair], keys[pair[1]], records[pair])
        except OSError as exc:
            if installing or exc.errno not in (errno.EROFS, errno.EACCES):
                raise
            print("Read-only installation: using the freshly verified RoboTwin inputs", file=sys.stderr)
    renderer = native.renderer_environment(os.environ)
    return {"items": [{**records[pair], "renderer_environment": renderer} for pair in selection]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--batch", type=Path)
    mode.add_argument("--install", type=Path)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    if args.batch:
        if args.batch.resolve(strict=True) != args.batch or args.batch.stat().st_size > 256 * 1024:
            parser.error("Batch request requires a bounded canonical file")
        batch = json.loads(args.batch.read_bytes())
        result = prepare(batch["source_path"], batch["configurations"], args.directory)
        print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    else:
        configs = [{"task_id": row["task_id"], "difficulty": row["groups"]["difficulty"]}
                   for row in get_protocol(PROTOCOL_ID)["configurations"]]
        prepare(args.install, configs, args.directory, installing=True)
        print(f"Verified local preparation inputs for {len(configs)} RoboTwin configurations")


if __name__ == "__main__":
    main()
