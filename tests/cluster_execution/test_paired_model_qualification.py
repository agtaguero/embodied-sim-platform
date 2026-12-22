"""RoboTwin and RoboCasa control flow with synthetic objects, Pods and worker results. No native execution."""

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.cluster_execution import ClusterExecutor, ClusterProfile, native_adapter
from local_platform.cluster_execution.artifact_store import bundles
from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE
from local_platform.cluster_execution.artifacts import seal_outputs
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner, VerifiedRemoteResult
from local_platform.cluster_execution.service import ClusterService
from local_platform.models import cluster_qualification as qualification
from tests.cluster_execution import test_executor as kube, test_gpu_pair_observations as records
from tests.cluster_execution.test_paired_gpu_dispatch import pair_evidence, shared
from tests.cluster_execution.test_project_gpu_pair import revision

rig, candidate, pair_run = kube.rig, records.candidate, records.pair_run


@pytest.fixture
def objects(monkeypatch, tmp_path):
    revisions, bodies = {}, {}

    def stage(files):
        obj, (path, _) = revision(tmp_path, len(revisions) + 1, files)
        revisions[obj["ref"]] = json.loads(Path(path).read_bytes())
        bodies[obj["ref"]] = files
        return obj

    monkeypatch.setattr(bundles, "import_files", lambda store, project, actor, key, files, **kw: stage(files))
    files = SimpleNamespace(bind=Mock(), hydrate=lambda path, **kw: [path] if path.is_file() else [])
    store = SimpleNamespace(resolve=lambda project, ref: revisions[ref], domain_files=files, stage=stage, bodies=bodies)
    monkeypatch.setattr("local_platform.cluster_execution.artifact_store.api.configured_artifacts", lambda _: store)
    return store


def synthetic_qualification(family, envelope, models, objects, output):
    """Stand in for observation capture and checkpoint inference while retaining the portable proof format."""
    payload = envelope["payload"]
    binding = output.parent / "model" / "binding.json"
    binding.parent.mkdir()
    binding.write_bytes(objects.bodies[payload["model_inputs"]["ref"]]["binding.json"])
    mount = dict(payload["model_inputs"], layout_version=1, mount_root=str(binding.parent))
    context = SimpleNamespace(output=output, envelope=envelope, check=lambda: None, model_mount=mount,
                              runtime_root=output.parent / "image")
    model = dict(models.model(payload["invocation"]["model_id"]), status="READY")
    return qualification._publish_proof(family, model, {}, [binding], None, mount, context)


@pytest.fixture(params=["robotwin", "robocasa"])
def site(request, rig, pair_run, objects, monkeypatch, tmp_path):
    family = request.param
    records.select_pair(pair_run, "pi05-" + family)
    node, _, document = pair_run[:3]
    node["metadata"]["name"] = "worker-node"
    rig.kube.save("nodes", node)
    rig.kube.objects["priorityclasses"] = {"batch": {"preemptionPolicy": "Never"}}
    document["handlers"].append(qualification.HANDLER)
    document["model_artifact"] = objects.stage({"binding.json": b"{}"})
    document["source_artifact"].update(objects.stage({ARCHIVE: b"scene"}))
    profile = ClusterProfile.from_dict(shared(document))
    config = replace(
        rig.config, profiles={profile.id: profile}, routes={family + "_model_validation": profile.id},
        artifact_backend="s3", volumes=(), callback_url="https://api/internal/v1",
    )

    # Replace the PostgreSQL queue with immediate dispatch through the real executor and fake Kubernetes API.
    def accept(scope, run_id, key, request):
        attempt = rig.store.create(scope=scope, run_id=run_id, namespace=rig.config.namespace, request=request)
        return {"task_id": attempt["attempt_id"]}

    monkeypatch.setattr(rig.store, "accept_task", accept, raising=False)
    monkeypatch.setattr(rig.store, "invalidate_absent_pods", Mock(), raising=False)
    rig.executor = executor = ClusterExecutor(rig.store, rig.client, config)
    monkeypatch.setattr(RemoteWorkerRunner, "_bound_handle",
                        lambda runner, key, bundle: RemoteHandle(runner, executor.dispatch_attempt(key)))
    cluster = ClusterService(executor)
    registry = qualification.ClusterModelQualifications(cluster)
    cluster.attach_model_adapters(model_qualifications=registry, external_models=object(), native_routing=object())
    models = qualification._MemoryModels(tmp_path / "catalog")
    control = SimpleNamespace(models=models, _owned=models.model, stop=cluster.stop,
                              compute_lock=object(), queue=Mock())
    service = SimpleNamespace(source=family + "_serial_native", manager=control, store=Mock())

    def complete_attempt(handle, *args, **kwargs):
        attempt = handle.attempt
        envelope = attempt["envelope"]
        handler, payload = envelope["handler"], envelope["payload"]
        job = rig.kube.objects["jobs"][attempt["job_name"]]
        pod = rig.kube.pod(job, name=attempt["job_name"] + "-pod")
        pod["status"]["containerStatuses"].append({"name": "policy", "state": {"running": {}}})
        assert envelope["profile_sha256"] == profile.sha256
        assert payload["model_inputs"]["ref"] == profile.model_artifact["ref"]
        assert payload["source_inputs"]["ref"] == profile.source_artifact["ref"]
        assert [c["resources"]["requests"]["nvidia.com/gpu.shared"] for c in pod["spec"]["containers"]] == ["1", "1"]
        evidence = pair_evidence(profile, "policy")
        started, auth, _ = kube.start(rig, attempt, pod, evidence)
        assert started["accepted"]
        key = handle.attempt_id
        output = tmp_path / key
        output.mkdir()
        invocation = payload["invocation"]
        if handler == qualification.HANDLER:
            assert attempt["scope"] == family + "_model_validation"
            assert invocation["kind"] == family and invocation["settings"] == profile.qualification[family]
            result = synthetic_qualification(family, envelope, models, objects, output)
        else:
            assert invocation["qualification_file"] == {"$input": "qualification.json"}
            proof = json.loads(objects.bodies[payload["artifact_ref"]]["files/qualification.json"])
            authorization = {k: proof[k] for k in ("model_id", "qualification_sha256")}
            stale = dict(authorization, qualification_sha256="0" * 64)
            with pytest.raises(AttemptFenced, match="registered"):
                executor.heartbeat(key, evidence={"qualification": stale}, **auth)
            assert executor.heartbeat(key, evidence={"qualification": authorization}, **auth)["accepted"]
            if handler == "service.native_preflight":
                cloud = {k: envelope[k] for k in ("profile_id", "profile_sha256", "image_digest")}
                result = {"preflight": {}, "cluster": cloud}
            else:
                assert handler == "service.native"
                (output / "execution-preflight.json").write_bytes(b"{}")
                result = {"native_result": {}}
        manifest = seal_outputs(output, {}, max_bytes=1024**2)
        publication = objects.stage({row["path"]: (output / row["path"]).read_bytes() for row in manifest["files"]})
        executor.publish(key, result=dict(status="succeeded", bootstrap=evidence, cleanup_complete=True,
                                          output_directory=str(output), artifact_ref=publication["ref"]), **auth)
        worker, policy = pod["status"]["containerStatuses"]
        worker["state"] = {"terminated": {"exitCode": 0}}
        if handler == qualification.HANDLER:
            assert not executor.reconcile(key)["cleanup_complete"]
            with pytest.raises(AttemptFenced, match="completed"):
                rig.store.record_qualification(key, result["qualification"])
        pod["status"]["phase"] = "Succeeded"
        policy["state"] = {"terminated": {"exitCode": 0}}
        job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
        completed = executor.reconcile(key)
        assert completed["cleanup_complete"] and completed["state"] == "succeeded"
        return VerifiedRemoteResult(handle, completed, result, output, manifest)

    monkeypatch.setattr(RemoteHandle, "wait", complete_attempt)
    model = registry.submit(control, family)
    ready = registry.execute(control, model["id"], family)
    assert ready["status"] == "READY"
    assert rig.store.qualification_record(model["id"])["profile_sha256"] == profile.sha256
    selection = {"model_id": model["id"]}
    _, frozen = native_adapter.prepare_native(cluster, service, {"plan": {}}, {"streams": []}, selection)
    return cluster, service, frozen, document


def execute(site, tmp_path):
    cluster, service, frozen, _ = site
    return native_adapter.execute_native(
        cluster, service, {"id": "run"}, {"cluster": frozen}, {}, tmp_path / "output", lambda: False,
    )


def test_shared_qualification_authorizes_preflight_and_execution(site, tmp_path):
    cluster, _, frozen, _ = site
    result, verified = execute(site, tmp_path)
    with verified:
        assert result["remote_execution"]["profile_sha256"] == frozen["profile_sha256"]
    assert {row["envelope"]["handler"] for row in cluster.executor.store.list()} == {
        qualification.HANDLER, "service.native_preflight", "service.native",
    }


@pytest.mark.parametrize("pool", ["exclusive", "changed-reserve"])
def test_same_images_cannot_reuse_the_qualification_after_a_pool_change(site, pool, tmp_path):
    cluster, service, frozen, document = site
    other = ClusterProfile.from_dict(document if pool == "exclusive" else shared(document, reserve=4095))
    cluster.executor.configuration.profiles[other.id] = other
    with pytest.raises(AttemptFenced, match="target-image profile"):
        native_adapter.prepare_native(cluster, service, {"plan": {}}, {"streams": []}, frozen["preflight_request"])
    with pytest.raises(AttemptFenced, match="target-image profile"):
        execute(site, tmp_path)
    assert len(cluster.executor.store.list()) == 2
