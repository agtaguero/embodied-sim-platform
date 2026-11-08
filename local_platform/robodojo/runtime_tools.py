"""Bind the native video writer to the encoder in its own environment."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from ..runtime_paths import runtime_env
from .contracts import read_json, regular_bytes


def native_tools(project, *, initialize=False):
    project = Path(project).resolve(strict=True)
    environment = runtime_env(project, "robodojo")
    entries = read_json(project / "config/runtime-specs/robodojo/source.json")["native_tools"]
    tools = {}
    for name, item in entries.items():
        binary = environment / item["path"]
        if binary.resolve(strict=True) != binary or not binary.is_relative_to(environment):
            raise ValueError(f"Native {name} must belong to its own runtime")
        if hashlib.sha256(regular_bytes(binary, limit=128 * 1024**2)).hexdigest() != item["sha256"] or not os.access(binary, os.X_OK):
            raise ValueError(f"Native {name} binary differs from its fixed executable")
        command = environment / "bin" / name
        if initialize and not command.exists() and not command.is_symlink():
            command.symlink_to(os.path.relpath(binary, command.parent))
        if command.resolve() != binary:
            raise ValueError(f"Missing or foreign native {name} entry; initialize the runtime tools")
        tools[name] = {"command": str(command), "binary": str(binary),
                       "sha256": item["sha256"], "version": item["version"]}
    return tools


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    print(json.dumps(native_tools(args.project_root, initialize=args.initialize), indent=2))
