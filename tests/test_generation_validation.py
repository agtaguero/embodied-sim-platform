import importlib.util
from pathlib import Path

import numpy as np
import pytest

from local_platform.generation.dataset import publish_dataset, write_episode

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/validation/validate_generation_capability.py"
spec = importlib.util.spec_from_file_location("generation_validation", SCRIPT)
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)


def recorded_dataset(tmp_path, *, constant=False):
    rgb = np.arange(3 * 4 * 4 * 3, dtype=np.uint8).reshape(3, 4, 4, 3)
    if constant:
        rgb[:] = 0
    arrays = {"obs__rgb": rgb, "obs__joint_position": np.zeros((3, 2)),
              "command__joint_position": np.ones((2, 2)), "rewards": np.array([0., 1.]),
              "terminated": np.array([False, True]), "truncated": np.array([False, False]),
              "sim_time_ns": np.array([0, 10, 20], np.int64)}
    metadata = {"task_id": "test-task", "profile": {"units": "rad"}, "provenance": {},
                "source_family_id": "family-test", "quality": {"native_success": True, "accepted": True}}
    relative = write_episode(tmp_path / "raw", "candidate-000000", arrays, metadata)
    publish_dataset(tmp_path / "raw", tmp_path / "datasets", {"id": "dataset-test", "status": "READY", "native_success_verified": True}, [relative])
    return tmp_path / "datasets/dataset-test"


def test_validation_independently_consumes_training_reader_and_rgb(tmp_path):
    report = validation.check_dataset(recorded_dataset(tmp_path))
    assert report["commands"] == report["training_reader_transitions"] == 2
    assert report["accepted_episodes"] == 1
    assert report["rgb_observation_samples"] == 3
    assert report["episodes"][0]["observation_frames"] == 3


def test_validation_rejects_constant_rgb(tmp_path):
    with pytest.raises(ValueError, match="constant image"):
        validation.check_dataset(recorded_dataset(tmp_path, constant=True))


def test_validation_cli_refuses_live_control_directory(tmp_path):
    (tmp_path / "platform.sqlite3").touch()
    with pytest.raises(SystemExit) as result:
        validation.main(["--recipe-id", "test-task", "--data-dir", str(tmp_path)])
    assert result.value.code == 2


@pytest.mark.parametrize("count", [1, 2, 9])
def test_diagnostics_cannot_emit_formal_admission_evidence(tmp_path, count):
    with pytest.raises(SystemExit) as result:
        validation.main(["--recipe-id", "test-task", "--data-dir", str(tmp_path / "data"),
                         "--episodes", str(count), "--evidence-output", str(tmp_path / "evidence.json")])
    assert result.value.code == 2
    assert not (tmp_path / "data").exists() and not (tmp_path / "evidence.json").exists()


@pytest.mark.parametrize("target", [None, 1])
def test_cli_default_is_formal_ten_and_explicit_one_remains_diagnostic(tmp_path, monkeypatch, target):
    import json
    from local_platform.generation import catalog, service
    from local_platform.generation.acceptance import FORMAL_POLICY
    count = 10 if target is None else target
    requests = []
    item = {"id": "test-task", "available": True, "identity_sha256": "recipe-id",
            "execution": {}, "method": "SCRIPT_PLANNER"}
    monkeypatch.setattr(catalog, "get_catalog", lambda *a, **kw: {"items": [item]})

    class FakeService:
        def __init__(self, *args): pass
        def start(self): pass
        def close(self): pass
        def create_plan(self, request):
            requests.append(request)
            return {"id": "plan", "sha256": "plan-id", "worker_code_sha256": "worker-id"}
        def submit(self, plan_id): return self.job("job")
        def job(self, job_id):
            return {"id": "job", "status": "succeeded", "attempted_candidates": count,
                    "accepted_episodes": count, "rejected_candidates": 0, "dataset_id": "dataset"}
        def _candidates(self, job_id): return []
        def dataset_directory(self, dataset_id): return tmp_path

    monkeypatch.setattr(service, "GenerationService", FakeService)
    monkeypatch.setattr(validation, "check_dataset", lambda directory:
                        {"accepted_episodes": count, "dataset_sha256": "dataset-id", "commands": count})
    report = tmp_path / "report.json"
    args = ["--recipe-id", "test-task", "--data-dir", str(tmp_path / "data"), "--report", str(report)]
    if target is None:
        args += ["--evidence-output", str(tmp_path / "evidence.json")]
    else:
        args += ["--episodes", str(target)]
    assert validation.main(args) == 0
    assert requests[0]["target_episodes"] == count
    result = json.loads(report.read_text())
    if target is None:
        entry = json.loads((tmp_path / "evidence.json").read_text())["recipes"]["test-task"]
        assert result["validation_scope"] == "formal" and entry["accepted_episodes"] == 10
        assert entry["acceptance_policy"] == FORMAL_POLICY
    else:
        assert result["validation_scope"] == "diagnostic" and "acceptance_policy" not in result


def test_validation_cli_unknown_recipe_is_selected_and_cannot_start_worker(tmp_path, monkeypatch):
    import json
    from local_platform.generation import catalog, service
    original = catalog.get_catalog
    calls = []
    def selected_only(config=None, refresh=False, *, recipe_ids=None):
        calls.append((refresh, recipe_ids))
        assert recipe_ids == ["misspelled.recipe"]
        return original(config, refresh=refresh, recipe_ids=recipe_ids)
    def forbidden(*args, **kwargs):
        raise AssertionError("Unknown recipe must fail before runtime probes or worker creation")
    monkeypatch.setattr(catalog, "get_catalog", selected_only)
    monkeypatch.setattr(catalog, "_runtime", forbidden)
    monkeypatch.setattr(service, "GenerationService", forbidden)
    report = tmp_path / "validation.json"
    status = validation.main(["--recipe-id", "misspelled.recipe", "--data-dir", str(tmp_path / "isolated"),
                              "--report", str(report)])
    result = json.loads(report.read_text())
    assert status == 1 and result["status"] == "failed"
    assert "Unknown generation recipe: misspelled.recipe" in result["error"]
    assert calls == [(True, ["misspelled.recipe"])]


@pytest.mark.parametrize("reason", ["source checksum differs", "runtime is missing"])
def test_validation_cli_keeps_selected_asset_and_runtime_failures_closed(tmp_path, monkeypatch, reason):
    import json
    from local_platform.generation import catalog, service
    def selected_only(config=None, refresh=False, *, recipe_ids=None):
        assert refresh and recipe_ids == ["selected.recipe"]
        return {"items": [{"id": "selected.recipe", "available": False, "reason": reason}]}
    def forbidden(*args, **kwargs):
        raise AssertionError("Failed native dependencies cannot start a worker")
    monkeypatch.setattr(catalog, "get_catalog", selected_only)
    monkeypatch.setattr(service, "GenerationService", forbidden)
    report = tmp_path / "validation.json"
    status = validation.main(["--recipe-id", "selected.recipe", "--data-dir", str(tmp_path / "isolated"),
                              "--report", str(report)])
    assert status == 1 and reason in json.loads(report.read_text())["error"]
