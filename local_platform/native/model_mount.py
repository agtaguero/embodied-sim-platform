"""Locate the immutable model revision made available to an allocated worker."""

import os
from pathlib import Path


def frozen_model_root():
    location = os.environ.get("SIM_PLATFORM_FROZEN_MODEL_ROOT")
    if location is None:
        return None
    root = Path(location)
    if (not root.is_absolute() or root.resolve() != root or not root.is_dir()
            or not os.statvfs(root).f_flag & os.ST_RDONLY):
        raise ValueError("Frozen model assets require their canonical read-only Pod mount")
    return root
