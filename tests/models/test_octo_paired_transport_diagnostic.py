"""Diagnostic scope: real Unix transport, tiny policy fixture, no model admission."""
import numpy as np

from scripts.validation import validate_octo_paired_transport as diagnostic


class Policy:
    def __init__(self):
        self.rng = np.array([0], dtype=np.uint32)
        self.resets = 0

    def reset(self, task):
        self.resets += 1

    def step(self, image, task):
        self.rng += 1
        return [{"value": image + self.rng[0]}, {"value": image.copy()}]


def test_paired_rpc_preserves_arguments_and_consumes_same_rng(monkeypatch):
    def sequence(policy, manifest):
        policy.reset("fixture")
        return [{"task": "fixture", "step": index, "reset": index == 0,
                 "output": diagnostic.encode(policy.step(np.arange(6).reshape(2, 3), "fixture"))}
                for index in range(2)]

    monkeypatch.setattr(diagnostic, "sequence", sequence)
    policy = Policy()
    result = diagnostic.paired_sequence(policy, [])
    assert result["arguments_and_order_equal"]
    assert result["final_rng_equal"]
    assert result["direct_final_rng"] == result["rpc_final_rng"] == [2]
    assert result["differences"] == []
    assert policy.resets == 2
    assert [row["method"] for row in result["traces"]["rpc"]] == ["reset", "step", "step"]
