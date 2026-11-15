import importlib.util
from pathlib import Path

import numpy as np
import pytest

from local_platform.data_assets.dataset import publish_dataset, write_episode

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/validation/validate_generation_capability.py"
spec = importlib.util.spec_from_file_location("generation_validation", SCRIPT)
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)


def recorded_dataset(tmp_path, *, constant=False, status='READY'):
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
    publish_dataset(tmp_path / "raw", tmp_path / "datasets", {"id": "dataset-test", "status": status, "native_success_verified": True}, [relative])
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


def test_partial_readback_is_explicit_and_does_not_rewrite_manifest(tmp_path):
    directory = recorded_dataset(tmp_path, status='PARTIAL')
    original = (directory/'manifest.json').read_bytes()
    with pytest.raises(ValueError, match='admitted-state'):
        validation.check_dataset(directory)
    result = validation.check_dataset(directory, allow_partial=True)
    assert result['accepted_episodes'] == 1 and result['training_reader_transitions'] == 2
    assert (directory/'manifest.json').read_bytes() == original


def test_validation_cli_refuses_live_control_directory(tmp_path):
    (tmp_path / "platform.sqlite3").touch()
    with pytest.raises(SystemExit) as result:
        validation.main(["--recipe-id", "test-task", "--data-dir", str(tmp_path)])
    assert result.value.code == 2


@pytest.mark.parametrize("gate_kind", ["current", "historical"])
@pytest.mark.parametrize("argument", ["--evidence-output", "--report"])
@pytest.mark.parametrize("alias", [False, True])
def test_validation_cli_cannot_write_current_or_historical_gate(tmp_path, monkeypatch, gate_kind, argument, alias):
    from local_platform.generation import catalog
    from local_platform.generation_control import service as service
    project = tmp_path / "project"
    current = project / "config/generation/capability-gate.json"
    historical = project / "docs/validation/validation-generation-capabilities.json"
    for path in (current, historical):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'original immutable gate bytes\n')
    monkeypatch.setattr(validation, "ROOT", project)
    monkeypatch.setattr(catalog, "EVIDENCE_PATH", current)
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(project))
    def forbidden(*args, **kwargs):
        pytest.fail("Protected output must be rejected before catalog probes or worker creation")
    monkeypatch.setattr(catalog, "get_catalog", forbidden)
    monkeypatch.setattr(service, "GenerationService", forbidden)
    output = current if gate_kind == "current" else historical
    if alias:
        link = tmp_path / "gate-alias.json"
        link.symlink_to(output)
        output = link
    data = tmp_path / "data"
    with pytest.raises(SystemExit) as result:
        validation.main(["--recipe-id", "test-task", "--data-dir", str(data), argument, str(output)])
    assert result.value.code == 2 and not data.exists()
    assert current.read_bytes() == historical.read_bytes() == b'original immutable gate bytes\n'


@pytest.mark.parametrize("count", [1, 2, 9])
def test_diagnostics_cannot_emit_formal_admission_evidence(tmp_path, count):
    with pytest.raises(SystemExit) as result:
        validation.main(["--recipe-id", "test-task", "--data-dir", str(tmp_path / "data"),
                         "--episodes", str(count), "--evidence-output", str(tmp_path / "evidence.json")])
    assert result.value.code == 2
    assert not (tmp_path / "data").exists() and not (tmp_path / "evidence.json").exists()


@pytest.mark.parametrize("target", [None, 1])
def test_cli_default_is_formal_ten_and_explicit_one_remains_diagnostic(tmp_path, monkeypatch, target):
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(validation.ROOT))
    import json
    from local_platform.generation import catalog
    from local_platform.generation_control import service as service
    from local_platform.generation.acceptance import ADMISSION_POLICY
    count = 10 if target is None else target
    requests, capacities = [], []
    item = {"id": "test-task", "available": True, "identity_sha256": "recipe-id",
            "execution": {}, "method": "SCRIPT_PLANNER"}
    monkeypatch.setattr(catalog, "get_catalog", lambda *a, **kw: {"items": [item]})

    class FakeService:
        def __init__(self, manager, *_):
            capacities.append(manager.compute_lock)
        def start(self):
            capacities[0].assert_owner()
        def close(self):
            assert capacities[0].snapshot()["active"] == []
        def create_plan(self, request):
            lease = capacities[0].claim("generation", "fixture-job", timeout=0)
            assert lease is not None and lease.pass_fds
            lease.release()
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
    from local_platform.execution_capacity import ExecutionCapacity
    replacement = ExecutionCapacity(tmp_path / "data").start()
    replacement.close()
    assert requests[0]["target_episodes"] == count
    result = json.loads(report.read_text())
    if target is None:
        entry = json.loads((tmp_path / "evidence.json").read_text())["recipes"]["test-task"]
        assert result["validation_scope"] == "formal" and entry["accepted_episodes"] == 10
        assert entry["acceptance_policy"] == ADMISSION_POLICY
    else:
        assert result["validation_scope"] == "diagnostic" and "acceptance_policy" not in result


@pytest.mark.parametrize('count,native_error', [(6, False), (0, False), (6, True)])
def test_formal_shortfall_writes_separate_admission_only_after_positive_clean_readback(tmp_path, monkeypatch, count, native_error):
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(validation.ROOT))
    import json
    from local_platform.generation import catalog
    from local_platform.generation_control import service as service
    item = {'id': 'test-task', 'available': True, 'identity_sha256': 'recipe-id',
            'execution': {}, 'method': 'SCRIPT_PLANNER'}
    monkeypatch.setattr(catalog, 'get_catalog', lambda *a, **k: {'items': [item]})
    original_job = {'id': 'job', 'status': 'partial' if count else 'failed', 'attempted_candidates': 20,
        'accepted_episodes': count, 'rejected_candidates': 20-count, 'dataset_id': 'dataset',
        'stopped_reason': 'candidate_budget'}
    reads = []

    class FakeService:
        def __init__(self, *a): pass
        def start(self): pass
        def close(self): pass
        def create_plan(self, request):
            assert request['target_episodes'] == 10
            return {'id': 'plan', 'sha256': 'plan-id', 'worker_code_sha256': 'old-worker'}
        def submit(self, _): return original_job.copy()
        def job(self, _): return original_job.copy()
        def _candidates(self, _): return [{'reason': 'native_execution_error'}] if native_error else []
        def dataset_directory(self, _): return tmp_path/'dataset'

    def readback(directory, *, allow_partial=False):
        reads.append((directory, allow_partial))
        return {'accepted_episodes': count, 'dataset_sha256': 'partial-dataset', 'commands': 12}

    monkeypatch.setattr(service, 'GenerationService', FakeService)
    monkeypatch.setattr(validation, 'check_dataset', readback)
    report, evidence = tmp_path/'report.json', tmp_path/'evidence.json'
    rc = validation.main(['--recipe-id', 'test-task', '--data-dir', str(tmp_path/'data'),
        '--report', str(report), '--evidence-output', str(evidence)])
    result = json.loads(report.read_text())
    assert original_job['status'] == ('partial' if count else 'failed')
    if count and not native_error:
        assert rc == 0 and reads == [(tmp_path/'dataset', True)]
        assert result['status'] == 'partial' and result['job_status'] == 'partial'
        assert result['admission_status'] == 'accepted_partial'
        entry = json.loads(evidence.read_text())['recipes']['test-task']
        assert entry['status'] == 'accepted_partial' and entry['worker_code_sha256'] == 'old-worker'
        assert entry['quantity_shortfall'] == {'actual': 6, 'target': 10, 'reason': 'candidate_budget'}
    else:
        assert rc == 1 and not reads and not evidence.exists() and result['status'] == 'failed'


def test_validation_cli_unknown_recipe_is_selected_and_cannot_start_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(validation.ROOT))
    import json
    from local_platform.generation import catalog
    from local_platform.generation_control import service as service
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
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(validation.ROOT))
    import json
    from local_platform.generation import catalog
    from local_platform.generation_control import service as service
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
