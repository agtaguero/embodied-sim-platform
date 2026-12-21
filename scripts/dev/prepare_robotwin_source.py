"""Package verified RoboTwin scenes and original installation evidence for an independent simulator."""

import argparse
import json
from pathlib import Path

from local_platform.cluster_execution.artifact_store import native_package, robotwin_inputs, source_layout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", required=True, type=Path)
    parser.add_argument("--layout", required=True, choices=tuple(robotwin_inputs.BUNDLES))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.name != source_layout.ARCHIVE:
        parser.error("Choose a new " + source_layout.ARCHIVE + " outside the runtime root")
    binding = source_layout.registration(args.layout)
    receipt = native_package.prepare(args.runtime_root, args.layout, args.output, binding)
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
