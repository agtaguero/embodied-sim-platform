"""Canonical installation locations, without legacy execution-path fallbacks.

These helpers only locate current installations. Frozen model/plan identities
must still be compared with the current runtime and revalidated after a move.
"""
from pathlib import Path
import os
import re


def _entry(root, section, name):
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) is None:
        raise ValueError("Runtime installation name must be one directory component")
    return Path(root) / ".runtimes" / section / name


def runtime_env(root, name):
    return _entry(root, "envs", name)


def runtime_python(root, name):
    # Resolving this symlink would discard the venv that defines dependencies.
    return runtime_env(root, name) / "bin/python"


def runtime_source(root, name):
    return _entry(root, "sources", name)


def runtime_overlay(root, name):
    return _entry(root, "overlays", name)


def frozen_model_root():
    location = os.environ.get("SIM_PLATFORM_FROZEN_MODEL_ROOT")
    if location is None:
        return None
    root = Path(location)
    if (not root.is_absolute() or root.resolve() != root or not root.is_dir()
            or not os.statvfs(root).f_flag & os.ST_RDONLY):
        raise ValueError("Frozen model assets require their canonical read-only Pod mount")
    return root
