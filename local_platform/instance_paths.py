"""Select the local platform instance without resolving symlinks in its path."""
import os
from pathlib import Path


def instance_directory(project_root, data_dir=None):
    selected = data_dir if data_dir is not None else os.environ.get("SIM_PLATFORM_DATA", project_root / ".local-data/platform")
    return Path(os.path.abspath(selected))
