"""Stable project and run locations; no service construction."""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WORKER_SCRIPT = ROOT / "local_platform" / "worker.py"
TERMINAL = {"succeeded", "failed", "cancelled"}
