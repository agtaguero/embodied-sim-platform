"""Prepare the registered LIBERO simulator trees for versioned native evaluation inputs."""
import argparse
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import libero_inputs, native_package, source_layout
from local_platform.evaluation_protocols import inspect_sources
from local_platform.runners.libero import source_identity
from local_platform.runtime_paths import runtime_source


def prepare(root, destination):
    layout = libero_inputs.EVALUATION_LAYOUT
    registered = source_layout.registration(layout)
    source = runtime_source(root, "libero-source")
    identity = source_identity(source)
    checked = inspect_sources(libero_inputs.EVALUATION_PROTOCOL, {"libero": source}, include_task_files=True)
    if identity["revision"] != registered[1]["revision"] or not checked["all_listed_files_match"]:
        raise ValueError("Installed LIBERO simulator or protocol inputs differ from their registration")
    return native_package.prepare(root, layout, destination, registered)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, args.output), sort_keys=True))
