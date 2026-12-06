import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from local_platform.cluster_execution.artifacts import canonical
from local_platform.cluster_pod.handlers import generation_publish
from local_platform.generation_control.service import GenerationService


def test_cloud_generation_freezes_target_image_and_refuses_legacy_plan(tmp_path, monkeypatch):
    from local_platform.cluster_execution import runner
    from local_platform.generation import catalog
    profile = SimpleNamespace(image="runtime@sha256:" + "a" * 64, sha256="b" * 64)
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile)
    service = GenerationService(SimpleNamespace(directory=tmp_path, cluster_execution=cluster), lambda: {})
    recipe = {"id": "unit", "provider": "unit", "identity_sha256": "image-recipe", "dependencies_ready": True,
              "execution": {"python": "/immutable/image/python"}}
    monkeypatch.setattr(catalog, "recipe_definitions", lambda: [(recipe, "unit")])
    calls = []
    class Runner:
        def __init__(self, _):
            pass
        def run(self, scope, identifier, handler, invocation, **kwargs):
            calls.append((scope, handler, invocation, kwargs["route"]))
            from tests.cluster_execution.sealed_result import worker_result
            return worker_result({"recipe": recipe, "worker_code_sha256": "worker",
                "cluster": {"image_digest": profile.image, "profile_sha256": profile.sha256}},
                attempt={"attempt_id": "preflight", "result_sha256": "receipt"},
                handle=SimpleNamespace(cleanup_inputs=lambda: None))
    monkeypatch.setattr(runner, "RemoteWorkerRunner", Runner)
    fresh = service._current_recipe("unit")
    assert fresh["execution"] == recipe["execution"]
    assert fresh["identity_sha256"] != recipe["identity_sha256"]
    assert not fresh["available"] and fresh["cluster"]["preflight_result_sha256"] == "receipt"
    assert calls == [("generation_freeze", "generation.freeze", {"recipe_id": "unit"}, "generation.unit")]
    from local_platform.native.content import digest
    old = {"id": "old", "status": "READY", "schema_version": "generation-plan.v1"}
    old["sha256"] = digest(old)
    with pytest.raises(HTTPException, match="旧本机生成计划"):
        service._verify_plan(old)


def test_remote_generation_publication_uses_private_output_and_no_controller_store(tmp_path):
    inputs = tmp_path / "input"; inputs.mkdir()
    output = tmp_path / "output"; output.mkdir()
    job = inputs / "job"; job.mkdir()
    identity = {"image_digest": "runtime@sha256:" + "a" * 64, "profile_sha256": "b" * 64}
    plan = {"recipe": {"id": "unit", "task_id": "unit-task", "method": "SCRIPT_PLANNER"},
            "request": {"target_episodes": 1, "split": "TRAIN", "max_bytes": 1024**2},
            "sha256": "frozen", "execution": {"python": "/immutable/image/python"}}
    document = {"schema": "cluster-generation-publication.v1", "cluster": identity, "job_id": "job",
                "jobs": {"job": {"id": "job", "lineage_id": "lineage"}}, "candidates": [],
                "plan": plan, "families": {}, "aliases": {}}
    path = inputs / "publication.json"; path.write_bytes(canonical(document))
    context = SimpleNamespace(output=output, envelope=identity, check=lambda: None)
    result = generation_publish({"document": str(path), "job_directory": str(job)}, context)
    assert result["manifest"]["status"] == "REJECTED"
    assert result["manifest"]["generation_id"] == "job"
    assert (output / result["dataset_prefix"] / "manifest.json").is_file()
    assert json.loads(path.read_bytes()) == document
    assert not list(tmp_path.rglob("*.sqlite3"))


@pytest.fixture
def retry_service(tmp_path):
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.native.content import digest

    profile = SimpleNamespace(image="runtime@sha256:" + "a" * 64, sha256="b" * 64)
    cluster = SimpleNamespace(profile_for=lambda *args, **kwargs: profile)
    service = GenerationService(SimpleNamespace(directory=tmp_path, cluster_execution=cluster), lambda: {})
    binding = {"route": "generation.recipe", "image_digest": profile.image, "profile_sha256": profile.sha256}
    recipe = {"id": "recipe", "available": True, "cluster": binding}
    service.releases = SimpleNamespace(resolve=lambda _: recipe)
    plan = {"id": "plan", "status": "READY", "schema_version": "generation-plan.cluster.v1",
            "cluster": binding, "recipe": recipe, "request": {"target_episodes": 2}}
    plan["sha256"] = digest(plan)
    atomic_json(service._resource("plans", "plan"), plan)
    return service


def test_cloud_retry_copies_checked_bytes_without_decoding_arrays(retry_service, monkeypatch):
    import hashlib
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.native.content import digest
    import local_platform.generation_control.service as module
    service = retry_service
    parent = {'id': 'parent', 'plan_id': 'plan', 'recipe_id': 'recipe', 'status': 'partial',
              'created_at': 'now', 'lineage_id': 'parent'}
    atomic_json(service._resource('jobs', 'parent'), parent)
    directory = service._job_dir('parent'); (directory / 'episodes').mkdir(parents=True)
    # Publication's independent Pod validates NPZ semantics. A coordinator only
    # copies content-bound bytes, so these intentionally opaque bytes suffice.
    raw = b'content-bound-opaque-array-archive'
    (directory / 'episodes/candidate-000000.npz').write_bytes(raw)
    metadata = {'array_file': 'episodes/candidate-000000.npz', 'size_bytes': len(raw),
                'array_sha256': hashlib.sha256(raw).hexdigest()}
    metadata['sha256'] = digest(metadata)
    atomic_json(directory / 'episodes/candidate-000000.json', metadata)
    candidate = {'candidate_id': 'candidate-000000', 'index': 0, 'seed': 42, 'status': 'accepted',
                 'episode_path': 'episodes/candidate-000000.json'}
    atomic_json(directory / 'candidates.json', [candidate])
    monkeypatch.setattr(module, 'read_episode', lambda *a, **kw: pytest.fail('Cloud retry decoded arrays on controller'))
    result = service.submit('plan', retry_of='parent')
    assert (service._job_dir(result['id']) / metadata['array_file']).read_bytes() == raw


def test_cloud_retry_rejects_changed_candidate_bytes(retry_service, monkeypatch):
    import local_platform.generation_control.service as module
    from local_platform.data_assets.dataset import atomic_json
    from local_platform.native.content import digest
    service = retry_service
    atomic_json(service._resource('jobs', 'parent'), {'id': 'parent', 'plan_id': 'plan', 'status': 'partial',
                'created_at': 'now', 'lineage_id': 'parent'})
    directory = service._job_dir('parent'); (directory / 'episodes').mkdir(parents=True)
    metadata = {'array_file': 'episodes/candidate-000000.npz', 'size_bytes': 5, 'array_sha256': 'a' * 64}
    metadata['sha256'] = digest(metadata)
    atomic_json(directory / 'episodes/candidate-000000.json', metadata)
    (directory / metadata['array_file']).write_bytes(b'other')
    atomic_json(directory / 'candidates.json', [{'candidate_id': 'candidate-000000', 'index': 0, 'seed': 42,
                'status': 'accepted', 'episode_path': 'episodes/candidate-000000.json'}])
    monkeypatch.setattr(module, 'read_episode', lambda *a, **kw: pytest.fail('Cloud retry decoded arrays'))
    with pytest.raises(ValueError, match='candidate bytes changed'):
        service.submit('plan', retry_of='parent')
