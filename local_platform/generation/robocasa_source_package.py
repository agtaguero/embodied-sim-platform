"""Prepare and verify a registered official RoboCasa replacement input tree."""
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import native_package
from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE, PREFIX, ROBOCASA_EVALUATION, mount_paths, registration, task_id
from .robocasa_mimicgen_tasks_runtime import task_binding

__all__ = ["ARCHIVE", "PREFIX", "layout", "prepare", "unpack"]


def layout(task_layout):
    return mount_paths(*registration(task_layout)) if task_layout == ROBOCASA_EVALUATION else mount_paths(*task_binding(task_id(task_layout)))


def prepare(runtime_root, task_layout, destination):
    registered = registration(task_layout) if task_layout == ROBOCASA_EVALUATION else task_binding(task_id(task_layout))
    return native_package.prepare(runtime_root, task_layout, destination, registered)


def unpack(path, destination, binding, deadline_check):
    name = binding["layout"]
    registered = registration(name) if name == ROBOCASA_EVALUATION else task_binding(task_id(name))
    native_package.unpack(path, destination, binding, deadline_check, registered)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--task", help="Registered MimicGen task")
    choice.add_argument("--layout", choices=[ROBOCASA_EVALUATION])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, args.layout or PREFIX + args.task, args.output), sort_keys=True))
