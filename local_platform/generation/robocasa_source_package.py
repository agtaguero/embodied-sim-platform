"""Prepare and verify a registered official RoboCasa replacement input tree."""
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import native_package, robocasa_inputs, source_layout
from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE, PREFIX, ROBOCASA_EVALUATION

__all__ = ["ARCHIVE", "PREFIX", "layout", "prepare", "unpack"]


def _registration(name):
    if name == ROBOCASA_EVALUATION:
        return source_layout.registration(name)
    key = source_layout.task_id(name)
    registered = source_layout.registration(name)
    if key == robocasa_inputs.SINK:
        from .robocasa_mimicgen_runtime import DEFINITION
        from .robocasa_sources import definition
        task = json.loads(DEFINITION.read_bytes())
        expected = {"source": definition(task["source_id"])}, task
    elif key in robocasa_inputs.DRAWERS:
        from .robocasa_mimicgen_drawers import runtime, source
        _, task = runtime.task_binding(key)
        expected = {"source": source._definition(key)}, task
    else:
        dedicated = robocasa_inputs.DOOR_PROVIDERS.get(key)
        if not dedicated:
            from .robocasa_mimicgen_tasks_runtime import task_binding as reader
        elif dedicated[1] == "robocasa_mimicgen_open_multi_door":
            from .robocasa_mimicgen_open_multi_door.runtime import task_binding as reader
        else:
            from .robocasa_mimicgen_multi_door_runtime import task_binding as reader
        expected = reader(key)
    if expected != registered:
        raise ValueError("Provider binding differs from the Pod mount registration")
    return registered


def layout(task_layout):
    return source_layout.mount_paths(*_registration(task_layout))


def prepare(runtime_root, task_layout, destination, *, assets_manifest=None):
    if task_layout == ROBOCASA_EVALUATION and Path(destination).name != ARCHIVE:
        raise ValueError("RoboCasa evaluation requires " + ARCHIVE)
    return native_package.prepare(runtime_root, task_layout, destination, _registration(task_layout),
                                  assets_manifest=assets_manifest)


def unpack(path, destination, binding, deadline_check):
    name = binding["layout"]
    native_package.unpack(path, destination, binding, deadline_check, _registration(name))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--task", help="Registered MimicGen task")
    choice.add_argument("--layout", choices=[ROBOCASA_EVALUATION])
    parser.add_argument("--assets-manifest", type=Path, help="Original registered evaluation manifest after relocation")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.assets_manifest and not args.layout:
        parser.error("--assets-manifest is only available for the evaluation layout")
    result = prepare(args.runtime_root, args.layout or PREFIX + args.task, args.output, assets_manifest=args.assets_manifest)
    print(json.dumps(result, sort_keys=True))
