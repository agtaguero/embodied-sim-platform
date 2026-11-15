"""Bind the native video writer to the encoder in its own environment."""
import argparse
import json
from pathlib import Path

from local_platform.native.runtime_tools import native_tools as _native_tools


def native_tools(project, *, initialize=False):
    return _native_tools(project, "robodojo", initialize=initialize)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    print(json.dumps(native_tools(args.project_root, initialize=args.initialize), indent=2))
