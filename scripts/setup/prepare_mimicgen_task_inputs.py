#!/usr/bin/env python3
"""Rebuild selected frozen MimicGen inputs without rewriting old evidence.

Run in generation-robocasa-mimicgen. The output contains a proposed binding;
review and validate it before updating the tracked task configuration.
"""
from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TASKS = ("OpenDrawer", "CloseDrawer", "OpenCabinet", "OpenFridge")


def compare_demonstrations(original, candidate, *, prepared=False):
    """Compare all raw demonstrations, allowing only official annotations."""
    import h5py
    import numpy as np

    def attributes(left, right):
        if set(left.attrs) != set(right.attrs) or any(
                not np.array_equal(left.attrs[key], right.attrs[key]) for key in left.attrs):
            raise ValueError("Demonstration metadata changed: " + left.name)

    def compare(left, right):
        if type(left) is not type(right):
            raise ValueError("Demonstration node type changed: " + left.name)
        attributes(left, right)
        if isinstance(left, h5py.Dataset):
            if left.dtype != right.dtype or left.shape != right.shape or not np.array_equal(left[()], right[()]):
                raise ValueError("Demonstration array changed: " + left.name)
        else:
            extra = {"datagen_info"} if prepared and left.name.count("/") == 2 else set()
            if set(right) != set(left) | extra:
                raise ValueError("Demonstration fields changed: " + left.name)
            for key in left:
                compare(left[key], right[key])

    with h5py.File(original, "r") as left, h5py.File(candidate, "r") as right:
        if set(left) != {"data"} or set(right) != {"data"}:
            raise ValueError("Expected exactly one unmasked source pool")
        if set(left["data"]) != {f"demo_{i}" for i in range(10)}:
            raise ValueError("Expected the frozen first ten demonstrations")
        compare(left["data"], right["data"])


def prepare(runtime_root, task_id, destination, *, asset_manifest_sha256=None):
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.generation.source_replay import file_hash
    from local_platform.runtime_paths import runtime_source
    from local_platform import robocasa_assets

    if task_id not in TASKS:
        raise ValueError("Unsupported selected task")
    root, destination = Path(runtime_root).resolve(), Path(destination).absolute()
    parent = root / ".local-data/generation-inputs"
    if (".." in destination.parts or not destination.is_relative_to(parent) or destination == parent
            or any(p.is_symlink() for p in (destination, *destination.parents))):
        raise ValueError("Use a new directory under runtime .local-data/generation-inputs")
    if destination.exists():
        raise FileExistsError(destination)
    if task_id in TASKS[:2]:
        from local_platform.generation.robocasa_mimicgen_drawers.runtime import task_binding
        from local_platform.generation.robocasa_mimicgen_drawers.source import prepare_input
        definition, task = task_binding(task_id)
        repositories = definition["sources"]
        asset_definition = definition
    else:
        from local_platform.generation.robocasa_mimicgen_open_multi_door_runtime import task_binding
        from local_platform.generation.robocasa_mimicgen_tasks_source import prepare_input
        _, task = task_binding(task_id)
        repositories = task["sources"]
        asset_definition = task
    assets = robocasa_assets.identity(
        root, expected_manifest_sha256=asset_manifest_sha256 or asset_definition["assets_manifest_sha256"],
        fresh=True)
    paths = {}
    for name, record in repositories.items():
        path = runtime_source(root, record["directory"])
        def git(*args):
            return subprocess.check_output(["git", "-C", str(path), *args], text=True, timeout=15).strip()
        if git("rev-parse", "HEAD") != record["revision"] or git("status", "--porcelain", "--untracked-files=no"):
            raise ValueError("Official source differs: " + name)
        paths[name] = path
        sys.path.insert(0, str(path))
    old_provenance = root / task["input_provenance"]
    old = json.loads(old_provenance.read_text())
    original = Path(old["hdf5_path"])
    old_prepared = root / task["prepared"]["path"]
    preserved = {str(p): file_hash(p) for p in (old_provenance, original, old_prepared)}
    if preserved[str(original)] != task["input_sha256"] or preserved[str(old_prepared)] != task["prepared"]["sha256"]:
        raise ValueError("Original frozen HDF5 differs; investigate before rebuilding")
    # Existing converters rehash selected source bytes and perform the official
    # bitwise action round trip. They refuse existing destinations themselves.
    source = prepare_input(root, task_id=task_id, output_directory=destination / "input")
    compare_demonstrations(original, source["hdf5_path"])
    for name, path in paths.items():
        module = importlib.import_module(name)
        if Path(module.__file__).resolve() != (path / name / "__init__.py").resolve():
            raise ValueError("Imported official module differs: " + name)
    from mimicgen.scripts.prepare_src_dataset import prepare_src_dataset
    prepared = destination / "prepared.hdf5"
    prepare_src_dataset(dataset_path=source["hdf5_path"], env_interface_name="MG_" + task_id,
                        env_interface_type="robosuite", filter_key=None, n=10, output_path=str(prepared))
    compare_demonstrations(source["hdf5_path"], prepared, prepared=True)
    if file_hash(source["hdf5_path"]) != source["sha256"]:
        raise ValueError("Official preparation modified its source")
    if any(file_hash(p) != sha for p, sha in preserved.items()):
        raise ValueError("Historical input changed during preparation")
    update = dict(input_provenance=str(Path(source["provenance_path"]).relative_to(root)),
                  input_provenance_sha256=file_hash(source["provenance_path"]), input_sha256=source["sha256"],
                  prepared={**task["prepared"], "path": str(prepared.relative_to(root)),
                            "sha256": file_hash(prepared), "source_input_sha256": source["sha256"]})
    result = dict(task_id=task_id, raw_demonstrations_equal=True, official_preparation_raw_equal=True,
                  historical_files_unchanged=preserved, binding_update=update,
                  assets_manifest_sha256=assets["manifest_sha256"])
    atomic_json(destination / "binding-update.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=TASKS)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--asset-manifest-sha256", help="Explicit reviewed asset pin when replacing a stale binding")
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, args.task, args.output_dir,
                             asset_manifest_sha256=args.asset_manifest_sha256), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
