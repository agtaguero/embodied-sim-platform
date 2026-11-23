"""Prepare and verify a registered official RoboCasa replacement input tree."""
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import native_package
from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE, PREFIX, mount_paths, task_id
from .robocasa_mimicgen_tasks_runtime import task_binding

__all__ = ["ARCHIVE", "PREFIX", "layout", "prepare", "unpack"]


def layout(task_layout):
    return mount_paths(*task_binding(task_id(task_layout)))


def prepare(runtime_root, task_layout, destination):
    registered = task_binding(task_id(task_layout))
    return native_package.prepare(runtime_root, task_layout, destination, registered)


def unpack(path, destination, binding, deadline_check):
    registered = task_binding(task_id(binding["layout"]))
    native_package.unpack(path, destination, binding, deadline_check, registered)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, PREFIX + args.task, args.output), sort_keys=True))
