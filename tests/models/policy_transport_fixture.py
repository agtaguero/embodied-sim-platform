"""Explicit test adapter and child-process entry point for RPC transport tests.

Only tests import this module. It reuses the VLA wire-test fixture and never
registers a synthetic model or changes the production adapter selection.
"""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from local_platform.vla.catalog import MODELS
from tests.models.test_vla_policy import ExplicitTestVLA


class TransportTestVLA(ExplicitTestVLA):
    weights_sha256 = "b" * 64
    model_kind = "vision_language_action"

    def __init__(self, config):
        if config["vla_key"] not in MODELS:
            raise ValueError("Transport fixtures require a registered VLA algorithm")
        super().__init__(config)
        self.manifest["algorithm"] = config["vla_key"]


if __name__ == "__main__":
    from unittest.mock import patch
    from local_platform.models.policy_runtime import main

    with patch("local_platform.vla.policy.VLAPolicy", TransportTestVLA):
        main()
