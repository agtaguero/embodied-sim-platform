"""Package a registered pair of ManiSkill demonstration files for a versioned source."""

import argparse
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import maniskill_inputs, native_package
from local_platform.cluster_execution.artifact_store.source_layout import registration


def prepare(root, source_id, destination):
    layout = maniskill_inputs.PREFIX + source_id
    # Hash the two registered members while writing. The provider independently
    # checks task, controller and episode metadata when freezing execution.
    return native_package.prepare(root, layout, destination, registration(layout))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.runtime_root, args.source_id, args.output), sort_keys=True))
