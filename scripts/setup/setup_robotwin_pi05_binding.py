#!/usr/bin/env python3
"""Prepare an offline RoboTwin Pi05 binding from a completed official installation."""
from pathlib import Path
import sys

ROOT = next(parent for parent in Path(__file__).resolve().parents
            if (parent / ".sim-platform-root").is_file())
sys.path.insert(0, str(ROOT))

from local_platform.robotwin_execution.installation import main


if __name__ == "__main__":
    raise SystemExit(main())
