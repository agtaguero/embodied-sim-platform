"""Per-invocation asset snapshots shared by native evaluation and its probe.

Reuse the generation inventory/resource parser without changing its schema or
generation workers. This module adds evaluation lifetime and batch semantics;
its implementation and both parser modules are part of the frozen identity.
"""
from copy import deepcopy
from pathlib import Path

from ..generation import robotwin_generation_assets as inventory


IMPLEMENTATION_FILES = (
    "local_platform/robotwin_execution/assets.py",
    "local_platform/generation/robotwin_generation_assets.py",
    "local_platform/generation/source_replay_assets.py",
)


class AssetSnapshot:
    def __init__(self, source, difficulty):
        self.variant = {"easy": "clean", "hard": "randomized"}[difficulty]
        self.identity, self.snapshot = inventory._read(source, self.variant, "aloha-agilex")
        self.source = Path(self.identity["source_path"])
        self.failure = None

    def binding(self, source, difficulty):
        if (Path(source) != self.source or
                {"easy": "clean", "hard": "randomized"}[difficulty] != self.variant):
            raise ValueError("RoboTwin asset snapshot does not match this configuration")
        return deepcopy(self.identity)

    def check(self):
        if self.failure is not None:
            raise self.failure
        try:
            current_root = inventory._root(self.source, self.variant, "aloha-agilex")
            if (current_root != self.source or
                    inventory._snapshot(self.source, self.variant) != self.snapshot):
                raise ValueError("RoboTwin assets changed during evaluation")
        except (OSError, ValueError) as error:
            self.failure = error
            raise


class AssetBatch:
    """Read bytes once per condition, and verify the complete batch at its end."""

    def __init__(self):
        self.snapshots = {}

    def get(self, source, difficulty):
        key = (str(source), difficulty)
        if key not in self.snapshots:
            self.snapshots[key] = AssetSnapshot(source, difficulty)
        return self.snapshots[key]

    def check(self):
        for snapshot in self.snapshots.values():
            snapshot.check()
