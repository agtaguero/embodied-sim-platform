"""Package one registered LIBERO demonstration with its complete native simulator data."""
import argparse
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import libero_inputs, native_package
from local_platform.cluster_execution.artifact_store.source_layout import registration
from local_platform.generation.source_replay_libero_suites.source import source_identity
from local_platform.runners import libero


def prepare(root, source_id, destination):
    identity = source_identity(source_id, root, fresh=True)
    layout = libero_inputs.PREFIX + source_id
    source, runtime = registration(layout)
    native = libero.source_identity(root / ".runtimes/sources/libero-source")
    if identity["source"] != source or native["revision"] != runtime["revision"]:
        raise ValueError("Native simulator or demonstration differs from the official registration")
    return native_package.prepare(root, layout, destination, (source, runtime))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, args.source_id, args.output), sort_keys=True))
