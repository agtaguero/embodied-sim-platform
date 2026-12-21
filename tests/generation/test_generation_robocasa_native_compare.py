"""The independent upstream comparison must use the pinned source and scratch."""
from contextlib import contextmanager
import sys
from types import ModuleType

import pytest

from scripts.validation import compare_robocasa_native_replay as audit


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    identity = {}
    for name in ("robocasa", "robosuite"):
        directory = tmp_path / name
        identity[name] = {"source_path": str(directory)}
        native = ModuleType(name)
        native.__file__ = str(directory / name / "__init__.py")
        monkeypatch.setitem(sys.modules, name, native)
    execution = {"runtime_root": str(tmp_path), "robocasa_source_identity": identity,
                 "software_renderer": {}}
    monkeypatch.setattr(audit, "read_manifest", lambda path: {"execution": execution})
    monkeypatch.setattr(audit, "iter_episodes", lambda *args: iter([({}, {})]))
    monkeypatch.setattr(audit, "configure", lambda _: None)
    monkeypatch.setattr(audit, "runtime_identity", lambda root: identity)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return execution


def test_native_comparison_checks_frozen_sources_before_import(inputs, monkeypatch):
    monkeypatch.setattr(audit, "runtime_identity", lambda root: {})
    monkeypatch.setattr(audit, "configure", lambda _: pytest.fail("configured mismatched source"))
    with pytest.raises(ValueError, match="Native sources differ"):
        audit.audit(None)


def test_native_comparison_rejects_preloaded_other_module(inputs, monkeypatch):
    monkeypatch.setattr(sys.modules["robosuite"], "__file__", __file__)
    with pytest.raises(ValueError, match="Native import differs"):
        audit.audit(None)


@pytest.mark.parametrize("fail", [False, True])
def test_native_playback_is_scoped_even_on_reset_failure(inputs, monkeypatch, fail):
    events = []

    @contextmanager
    def scratch(root):
        assert root == inputs["runtime_root"]
        events.append("enter")
        try:
            yield
        finally:
            events.append("leave")

    def compare(manifest, metadata, arrays):
        assert manifest["execution"] == inputs
        events.append("compare")
        if fail:
            raise RuntimeError("incomplete reset")
        return "complete"

    monkeypatch.setattr(audit, "replay_object_scratch", scratch)
    monkeypatch.setattr(audit, "_compare_episode", compare)
    if fail:
        with pytest.raises(RuntimeError, match="incomplete reset"):
            audit.audit(None)
    else:
        assert audit.audit(None) == "complete"
    assert events == ["enter", "compare", "leave"]


def comparison(steps):
    arrays = {"obs__robot0_joint_pos": None, "obs__rgb_left": None, "state__native_success": None}
    fields = {name: {"frames": steps + 1, "different_frames": 0}
              for name in ("state", "success", "done", "robot0_joint_pos", "left")}
    fields["reward"] = {"frames": steps, "different_frames": 0}
    return arrays, fields


def test_zero_tolerance_results_require_full_coverage_even_if_success_agrees():
    arrays, fields = comparison(5)
    assert audit.comparison_summary(arrays, fields, 5) == {
        "compared_fields_exact": True, "differing_fields": []}
    fields["left"]["different_frames"] = 1
    fields["state"]["different_frames"] = 4
    assert audit.comparison_summary(arrays, fields, 5) == {
        "compared_fields_exact": False, "differing_fields": ["left", "state"]}


@pytest.mark.parametrize("key", ["robot0_joint_pos", "left", "done", "state", "reward"])
def test_missing_or_short_frame_series_cannot_be_called_exact(key):
    arrays, fields = comparison(5)
    fields[key]["frames"] -= 1
    with pytest.raises(ValueError, match="coverage"):
        audit.comparison_summary(arrays, fields, 5)
    del fields[key]
    with pytest.raises(ValueError, match="coverage"):
        audit.comparison_summary(arrays, fields, 5)
