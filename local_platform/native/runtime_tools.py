"""Bind native command-line tools to binaries in their own runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from local_platform.runtime_paths import runtime_env


def native_tools(project, runtime, *, initialize=False):
    project = Path(project).resolve(strict=True)
    environment = runtime_env(project, runtime)
    entries = json.loads((project / "config/runtime-specs" / runtime / "source.json").read_text())["native_tools"]
    tools = {}
    for name, item in entries.items():
        if Path(name).name != name or name in {".", ".."}:
            raise ValueError("Native tool names must be single path components")
        binary = environment / item["path"]
        if binary.resolve(strict=True) != binary or not binary.is_relative_to(environment):
            raise ValueError(f"Native {name} must belong to its own runtime")
        before = binary.stat()
        if not binary.is_file() or before.st_size > 128 * 1024**2:
            raise ValueError(f"Native {name} is not a bounded executable file")
        digest = hashlib.sha256()
        with binary.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        after = binary.stat()
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(before, field) != getattr(after, field) for field in fields):
            raise ValueError(f"Native {name} changed while being verified")
        if digest.hexdigest() != item["sha256"] or not os.access(binary, os.X_OK):
            raise ValueError(f"Native {name} binary differs from its fixed executable")
        command = environment / "bin" / name
        if command.parent.resolve(strict=True) != command.parent:
            raise ValueError("Native command directory must belong to its own runtime")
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
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    print(json.dumps(native_tools(args.project_root, args.runtime, initialize=args.initialize), indent=2))
