"""Reuse existing runtime assets read-only, preserving every pinned source file."""
from pathlib import Path
import sys


def link_assets(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if not source.is_dir() or source == destination:
        raise ValueError("Expected a separate existing runtime asset directory")
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        if path.is_file() and relative.parts[0] in {"textures", "generative_textures", "fixtures", "objects"}:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.symlink_to(path)


if __name__ == "__main__":
    link_assets(*sys.argv[1:])
