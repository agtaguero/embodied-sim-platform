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
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.generation.catalog import MIMICGEN_TASK_BINDINGS

DRAWERS = ("OpenDrawer", "CloseDrawer")
DYNAMIC_DOORS = ("OpenCabinet", "OpenFridge")
PICK_PLACE = tuple(task for task, _, _ in MIMICGEN_TASK_BINDINGS if task.startswith("PickPlace"))
TASKS = DRAWERS + DYNAMIC_DOORS + PICK_PLACE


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


def prepare(runtime_root, task_id, destination, *, asset_manifest_sha256=None, source_archive=None):
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.generation import software_egl
    from local_platform.generation.robocasa_shared.source_repositories import frozen_sources
    from local_platform.generation.source_replay import file_hash
    from local_platform import robocasa_assets

    if task_id not in TASKS:
        raise ValueError("Unsupported selected task")
    if source_archive is not None and task_id not in PICK_PLACE:
        raise ValueError("Archive installation requires a registered PickPlace source binding")
    root, destination = Path(runtime_root).resolve(), Path(destination).absolute()
    parent = root / ".local-data/generation-inputs"
    if (".." in destination.parts or not destination.is_relative_to(parent) or destination == parent
            or any(p.is_symlink() for p in (destination, *destination.parents))):
        raise ValueError("Use a new directory under runtime .local-data/generation-inputs")
    if destination.exists():
        raise FileExistsError(destination)
    if task_id in DRAWERS:
        from local_platform.generation.robocasa_mimicgen_drawers.runtime import task_binding
        from local_platform.generation.robocasa_mimicgen_drawers.source import prepare_input
        definition, task = task_binding(task_id)
        repositories = definition["sources"]
        asset_definition = definition
    else:
        if task_id in DYNAMIC_DOORS:
            from local_platform.generation.robocasa_mimicgen_open_multi_door.runtime import task_binding
        else:
            from local_platform.generation.robocasa_mimicgen_tasks_runtime import task_binding
        from local_platform.generation.robocasa_mimicgen_tasks_source import prepare_input
        definition, task = task_binding(task_id)
        repositories = task["sources"]
        asset_definition = task
    assets = robocasa_assets.identity(
        root, expected_manifest_sha256=asset_manifest_sha256 or asset_definition["assets_manifest_sha256"],
        fresh=True)
    paths = {name: Path(source["path"]) for name, source in frozen_sources(root, repositories).items()}
    for path in paths.values():
        sys.path.insert(0, str(path))
    original, preserved = None, {}
    if source_archive is not None:
        from local_platform.generation.robocasa_mimicgen_tasks_source import install_source
        from local_platform.generation.source_replay import checked_file
        checked_file(Path(source_archive), definition["source"], fresh=True)
        install_source(task_id, root, source_archive)
    else:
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
    if original is not None:
        compare_demonstrations(original, source["hdf5_path"])
    software_egl.configure(software_egl.identity(fresh=True))
    for name, path in paths.items():
        module = importlib.import_module(name)
        if Path(module.__file__).resolve() != (path / name / "__init__.py").resolve():
            raise ValueError("Imported official module differs: " + name)
    from mimicgen.scripts.prepare_src_dataset import prepare_src_dataset
    prepared = destination / "prepared.hdf5"
    prepare_src_dataset(dataset_path=source["hdf5_path"], env_interface_name=task["prepared"]["interface_name"],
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
    result = dict(task_id=task_id, raw_demonstrations_equal=True if original is not None else None,
                  official_preparation_raw_equal=True,
                  historical_files_unchanged=preserved, binding_update=update,
                  assets_manifest_sha256=assets["manifest_sha256"])
    if source_archive is not None:
        result["published_archive_sha256"] = definition["source"]["sha256"]
    atomic_json(destination / "binding-update.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=TASKS)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--asset-manifest-sha256", help="Explicit reviewed asset pin when replacing a stale binding")
    parser.add_argument("--source-archive", type=Path,
                        help="Rebuild a registered PickPlace task directly from its pinned public human tar")
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, args.task, args.output_dir,
                             asset_manifest_sha256=args.asset_manifest_sha256,
                             source_archive=args.source_archive), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
