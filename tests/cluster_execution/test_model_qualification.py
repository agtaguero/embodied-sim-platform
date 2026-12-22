"""Portable qualification/fencing contracts; synthetic fixtures grant no native readiness."""
from copy import deepcopy
import json
from pathlib import Path
import queue
import threading
from types import SimpleNamespace

import pytest

from local_platform.models import cluster_qualification as qualification
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.store import AttemptStore


def test_model_list_keeps_other_registrations_while_one_proof_is_unreadable(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.app.http import mount_local_middleware
    from local_platform.app.model_api import mount_model_api
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.models.control import ModelControl
    from local_platform.robotwin_execution.model_registry import PROFILE, RoboTwinModelRegistry

    models = ModelControl(tmp_path, None, SimpleNamespace())
    profile = SimpleNamespace(id="deployed", image="image@sha256:" + "a" * 64, sha256="b" * 64)
    cluster = SimpleNamespace(executor=SimpleNamespace(store=SimpleNamespace(directory=tmp_path),
                              configuration=SimpleNamespace(profiles={profile.id: profile})))
    facade = qualification.ClusterModelQualifications(cluster)
    cluster.model_qualifications = facade
    manager = SimpleNamespace(models=models, directory=tmp_path, compute_lock=models.compute_lock)
    manager.compute_lock.cluster_execution = cluster
    registry = RoboTwinModelRegistry(manager)
    models.attach_native_registry(registry)
    native = dict(id="0123456789abcdef", model_kind="vision_language_action", algorithm="pi05-libero",
                  execution_profile=PROFILE, status="READY", model_ready=True)
    other = dict(native, id="fedcba9876543210", execution_profile=None, cluster_model_kind="vla",
                 cluster_profile_id=profile.id, cluster_profile_sha256=profile.sha256,
                 cluster_image_digest=profile.image, cluster_qualification_sha256="c" * 64)
    models._save("models", native)
    models._save("models", other)
    monkeypatch.setattr(facade, "_profile", lambda *args, **kwargs: "target")
    def proof(identifier, profile):
        raise VersionReadUnavailable("temporary fixed-version read")
    app = FastAPI()
    mount_local_middleware(app)
    mount_model_api(app, manager, registry, None)
    try:
        with TestClient(app) as client, monkeypatch.context() as fault:
            fault.setattr(facade, "binding", proof)
            assert client.get("/api/models/" + native["id"]).status_code == 503
            with pytest.raises(VersionReadUnavailable):
                registry.model(native["id"], require_ready=True)
            response = client.get("/api/models")
            assert response.status_code == 200
            rows = {row["id"]: row for row in response.json()["items"]}
            assert rows[other["id"]] == other
            assert rows[native["id"]]["status"] == "BLOCKED" and not rows[native["id"]]["model_ready"]
            assert rows[native["id"]]["error"] and models._get("models", native["id"]) == native
        monkeypatch.setattr(facade, "binding", lambda *_: {"verified": True})
        assert {row["status"] for row in models.list()} == {"READY"}
    finally:
        models.db.close()


def proof_for(path):
    content = [{"path": str(path), **qualification._file_identity(path)}]
    value = {"schema": qualification.SCHEMA, "model_id": "0123456789abcdef", "kind": "robotwin",
        "profile_id": "test", "profile_sha256": "a" * 64, "image_digest": "image@sha256:" + "b" * 64,
        "real_model_forward": True, "native_control_verified": False,
        "model": {"id": "0123456789abcdef", "status": "READY"}, "manifest": None,
        "binding": {"model_id": "0123456789abcdef", "binding_path": str(path)},
        "input_content": content, "input_content_sha256": qualification._digest(content)}
    value["qualification_sha256"] = qualification._digest(value)
    return value


def test_released_model_follows_the_sealed_attempt_and_rollback_keeps_the_registration(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from local_platform.cluster_execution.configuration import ClusterProfile
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.execution_capacity.resources import Resources
    from tests.cluster_execution.test_profile_v2 import cpu_profile

    material = tmp_path / "weights"
    material.write_bytes(b"fixture")
    proof = proof_for(material)
    mid = proof["model_id"]
    proof["model"].update(name="validation", created_at="validation-time")
    archive = {"ref": "artifact://default/" + str(uuid4()) + "@1", "sha256": "e" * 64}
    base = ClusterProfile("test", proof["image_digest"], (qualification.HANDLER,), Resources(1, 512, 0, 1024))
    profile = ClusterProfile.from_dict(dict(cpu_profile(base), model_artifact=archive))
    proof["profile_sha256"] = profile.sha256
    proof["qualification_sha256"] = qualification._digest({k: v for k, v in proof.items() if k != "qualification_sha256"})
    artifact = str(uuid4())
    store = AttemptStore(tmp_path / "ledger")
    try:
        old_profile = replace(profile, image="previous@sha256:" + "d" * 64)
        previous = {**proof, "profile_sha256": old_profile.sha256, "image_digest": old_profile.image}
        previous["qualification_sha256"] = qualification._digest({k: v for k, v in previous.items() if k != "qualification_sha256"})
        enrolled = recorded_attempt(store, previous, run_id="qualification-" + mid, snapshot=old_profile.snapshot())
        store.record_qualification(enrolled["attempt_id"], previous)
        attempt = recorded_attempt(store, proof, snapshot=profile.snapshot(), result={"status": "succeeded", "cleanup_complete": True,
                                  "artifact_ref": f"artifact://default/{artifact}@1"})
        select = dict(attempt_id=attempt["attempt_id"], qualification_sha256=proof["qualification_sha256"], profile_id=profile.id)
        path = tmp_path / "ledger" / "models" / mid / "qualifications" / select["attempt_id"] / "cluster-qualification.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(proof))
        bound = dict(file_path=path.name, artifact_id=artifact, revision=1, sha256=qualification._file_identity(path)["sha256"])
        files = SimpleNamespace(name=str, lookup=lambda _: [bound], confirms=lambda dest, sha: dest == path,
                                hydrate=lambda dest, **kw: [dest])
        config = SimpleNamespace(artifact_backend="s3", profiles={"test": profile}, release_model_qualifications={mid: select})
        service = SimpleNamespace(executor=SimpleNamespace(store=store, configuration=config, artifacts=SimpleNamespace(domain_files=files)))
        facade = qualification.ClusterModelQualifications(service)
        original = dict(id=mid, name="enrolled", status="READY", created_at="original", cluster_model_kind="robotwin",
                        cluster_qualification_sha256=previous["qualification_sha256"])
        new = facade.project_registered(original)
        assert new["cluster_qualification_sha256"] == select["qualification_sha256"] and new["id"] == mid
        assert (new["name"], new["created_at"]) == ("enrolled", "original")
        legacy = {key: value for key, value in original.items() if key != "created_at"}
        assert facade.project_registered(legacy) == {key: value for key, value in new.items() if key != "created_at"}
        assert original["cluster_qualification_sha256"] == previous["qualification_sha256"]
        assert store.qualification_record(mid)["attempt_id"] == enrolled["attempt_id"]
        protocol = AttemptProtocol(SimpleNamespace(authenticate=lambda *_, **kw: store.get(attempt["attempt_id"]),
            heartbeat=lambda *_, **kw: {"cancel_requested": False}), config)
        protocol.release_qualification_binding = facade.binding
        auth = dict(fencing_token=1, pod_uid="pod", token="worker")
        callback = {"qualification": {"model_id": mid, "qualification_sha256": proof["qualification_sha256"]}}
        assert protocol.heartbeat("consumer", evidence=callback, **auth)["accepted"]
        with pytest.raises(AttemptFenced, match="outside its release profile"):
            protocol.heartbeat("consumer", evidence={"qualification": dict(callback["qualification"],
                               qualification_sha256=previous["qualification_sha256"])}, **auth)
        bound["revision"] = 2
        with pytest.raises(AttemptFenced, match="sealed worker publication"):
            facade.project_registered(original)
        bound["revision"] = 1
        select["qualification_sha256"] = "0" * 64
        with pytest.raises(AttemptFenced, match="digest differs"):
            facade.project_registered(original)
        config.release_model_qualifications.clear()
        assert facade.project_registered(original) is original
    finally:
        store.close()


def recorded_attempt(store, proof, *, handler=qualification.HANDLER, run_id="fixture", retry=False,
                     scope="robotwin_model_validation", payload=None, result=None, frozen=None, snapshot=None):
    request = {"profile_id": "test", "profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"],
        "handler": handler, "payload": payload or {"invocation": {"model_id": proof["model_id"]}},
        "requirements": {"cpu_slots": 1, "memory_mib": 512, "gpu_memory_mib": 1024, "ephemeral_storage_mib": 1024},
        "callback_url": "https://controller.example", "deadline_seconds": 3600}
    if snapshot is not None:
        request.update(profile_snapshot=snapshot, requirements=snapshot["resources"], deadline_seconds=snapshot["budgets"]["wall_seconds"])
    value = store.create(scope=scope, run_id=run_id, namespace="test", request=frozen or request, retry=retry)
    store.submission_started(value["attempt_id"])
    store.bind_job(value["attempt_id"], "job-uid")
    auth = {"fencing_token": value["fencing_token"], "pod_uid": "pod-uid", "token": store.worker_token(value["attempt_id"])}
    gpu = value["envelope"]["requirements"]["gpu_memory_mib"]
    evidence = {"cuda_visible_uuids": ["GPU-10203040-abcd-4567-8000-0123456789ab"] if gpu else []}
    store.start_worker(value["attempt_id"], evidence=evidence, **auth)
    if callable(result):
        result = result(store.get(value["attempt_id"]))
    store.publish(value["attempt_id"], result={"status": "succeeded", "cleanup_complete": True,
                                               "bootstrap": evidence, **(result or {})}, **auth)
    store.observe_pod(value["attempt_id"], {"metadata": {"uid": "pod-uid", "name": "pod"},
        "status": {"phase": "Succeeded", "containerStatuses": [{"state": {"terminated": {"exitCode": 0}}}]}})
    store.mark_reclaimed(value["attempt_id"])
    return value


@pytest.mark.parametrize("interrupt_at", ["cluster-qualification.json", "record"])
def test_first_retained_qualification_can_retry_after_partial_publication(tmp_path, monkeypatch, interrupt_at):
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner, VerifiedRemoteResult
    from local_platform.integration.native_profile import IO_PROFILE

    sample = tmp_path / "input"
    sample.write_bytes(b"offline fixture")
    proof = proof_for(sample)
    identifier = proof["model_id"]
    retained = {"ref": "artifact://default/80000000-0000-4000-8000-000000000078@1", "sha256": "c" * 64}
    profile = SimpleNamespace(id="test", sha256=proof["profile_sha256"], image=proof["image_digest"],
        model_artifact=retained, qualification={"vla": {"algorithms": ["pi05-libero"]}},
        handlers=(qualification.HANDLER,), resources=SimpleNamespace(gpu_memory_mib=24576),
        gpu_class=SimpleNamespace(memory_mib=24576))
    models = qualification._MemoryModels(tmp_path / "catalog")
    control = SimpleNamespace(models=models, _owned=models.model, stop=threading.Event(), queue=queue.Queue(),
                              compute_lock=SimpleNamespace())
    models._save("models", {"id": identifier, "status": "BLOCKED", "name": "retained", "created_at": "old",
                            "algorithm": "pi05-libero", "benchmark_id": "libero", "execution_profile": IO_PROFILE,
                            "retained_model_artifact": retained})
    store = AttemptStore(tmp_path / "ledger")
    config = SimpleNamespace(routes={}, profiles={profile.id: profile}, controller_input_root=tmp_path / "inputs",
                             controller_output_root=tmp_path / "outputs")
    executor = SimpleNamespace(store=store, configuration=config, resolve_profile=lambda *_: profile)
    facade = qualification.ClusterModelQualifications(SimpleNamespace(executor=executor))
    attempts = []

    def run(runner, scope, run_id, handler, invocation, *, route, profile, cancelled):
        assert not cancelled() and handler == qualification.HANDLER
        number = len(attempts) + 1
        assert run_id == "qualification-" + identifier + ("" if number == 1 else "-round-2")
        current = models.model(identifier)
        manifest = {"id": identifier, "created_at": "worker-" + str(number)}
        row = dict(current, status="READY", manifest_sha256=qualification._digest(manifest))
        value = dict(proof, kind="vla", model=row, manifest=manifest)
        value["qualification_sha256"] = qualification._digest({k: v for k, v in value.items() if k != "qualification_sha256"})
        attempt = recorded_attempt(store, value, scope=scope, run_id=run_id)
        attempts.append(attempt["attempt_id"])
        output = tmp_path / ("worker-" + str(number))
        original = output / "qualification" / "models" / identifier / "manifest.json"
        original.parent.mkdir(parents=True)
        original.write_text(json.dumps(manifest))
        member = output / "cluster-qualification.json"
        member.write_text(json.dumps(value))
        listing = {"files": [{"path": str(p.relative_to(output)), **qualification._file_identity(p)}
                             for p in (original, member)]}
        return VerifiedRemoteResult(RemoteHandle(runner, attempt), store.get(attempt["attempt_id"]),
                                    {"qualification": value}, output, listing)

    def failed(*args, **kwargs):
        raise ValueError("publication interrupted")

    copy = VerifiedRemoteResult.copy_file
    def partial(self, name, destination, **kwargs):
        if name == interrupt_at:
            failed()
        return copy(self, name, destination, **kwargs)

    monkeypatch.setattr(RemoteWorkerRunner, "run", run)
    try:
        initial = facade.submit(control, "vla", algorithm="pi05-libero")
        assert initial["id"] == identifier and initial["qualification_round"] == 1
        with monkeypatch.context() as fault:
            if interrupt_at == "record":
                fault.setattr(store, "record_qualification", failed)
            else:
                fault.setattr(VerifiedRemoteResult, "copy_file", partial)
            with pytest.raises(ValueError, match="publication interrupted"):
                facade.execute(control, identifier, "vla")
        assert store.qualification_record(identifier) is None and models.model(identifier)["status"] == "REJECTED"
        retry = facade.submit(control, "vla", algorithm="pi05-libero")
        assert retry["id"] == identifier and retry["qualification_round"] == 2
        assert "previous_qualification_attempt" not in retry
        current = facade.execute(control, identifier, "vla")
        assert current["status"] == "READY" and current["created_at"] == "old"
        root = facade.directory / identifier
        folders = [root / "qualifications" / aid for aid in attempts]
        assert [(json.loads((folder / "manifest.json").read_bytes()))["created_at"]
                for folder in folders] == ["worker-1", "worker-2"]
        assert not (root / "manifest.json").exists()
        assert store.qualification_record(identifier)["attempt_id"] == attempts[1]
        assert facade.binding(identifier, profile)["manifest"]["created_at"] == "worker-2"
    finally:
        store.close()


def test_model_admission_requires_registered_completed_attempt_and_current_content(tmp_path):
    source = tmp_path / "model-content"
    source.write_bytes(b"synthetic input; no model qualification")
    proof = proof_for(source)
    store = AttemptStore(tmp_path / "ledger")
    envelope = {"profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"]}
    calls = []

    class Control:
        def call(self, operation, **fields):
            calls.append(operation)
            store.verify_qualification(**fields["evidence"]["qualification"], **envelope)
            return {"accepted": True, "cancelled": False}

    context = SimpleNamespace(envelope=envelope, control=Control(), check=lambda: None)
    try:
        with pytest.raises(AttemptFenced, match="no registered"):
            qualification.verify_proof(proof, context)
        attempt = recorded_attempt(store, proof)
        store.record_qualification(attempt["attempt_id"], proof)
        assert qualification.verify_proof(proof, context) == proof
        # An identical file with a new inode remains the same qualified content.
        replacement = tmp_path / "replacement"
        replacement.write_bytes(source.read_bytes())
        replacement.replace(source)
        assert qualification.verify_proof(proof, context) == proof
        source.write_bytes(b"changed bytes")
        with pytest.raises(AttemptFenced, match="bytes changed"):
            qualification.verify_proof(proof, context)
        forged = deepcopy(proof)
        forged["input_content"][0].update(qualification._file_identity(source))
        forged["input_content_sha256"] = qualification._digest(forged["input_content"])
        forged["qualification_sha256"] = qualification._digest({k: v for k, v in forged.items() if k != "qualification_sha256"})
        with pytest.raises(AttemptFenced, match="no registered"):
            qualification.verify_proof(forged, context)
        assert calls and set(calls) == {"heartbeat"}
    finally:
        store.close()


@pytest.mark.parametrize("kind,after_failure", [
    ("vla", "retry"), ("vla", "wait"), ("vla", "before_start"), ("vla", "wrong_settings"),
    ("robotwin", "restart"), ("robocasa", "cancel"), ("robotwin", "dispatch"),
    ("robotwin", "cache_copy"), ("vla", "cache_wait"), ("vla", "cache_before_start"),
    ("robotwin", "cache_exhausted"), ("robotwin", "owner_missing"), ("robotwin", "owner_changed"),
])
def test_qualification_publication_reuses_completed_attempt(tmp_path, monkeypatch, kind, after_failure):
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner, VerifiedRemoteResult
    from local_platform.execution_capacity.resources import Resources
    from local_platform.execution_errors import ReplicaCacheStateError, VersionReadUnavailable
    from local_platform.models.control import ModelControl

    sample = tmp_path / "input"
    sample.write_bytes(b"synthetic model input")
    old = proof_for(sample)
    old["kind"] = kind
    old["qualification_sha256"] = qualification._digest({k: v for k, v in old.items() if k != "qualification_sha256"})
    identifier = old["model_id"]
    run_id = "qualification-" + identifier
    proof = dict(old, kind=kind, profile_sha256="c" * 64, model=dict(old["model"], name="fixture"))
    proof["qualification_sha256"] = qualification._digest({k: v for k, v in proof.items() if k != "qualification_sha256"})
    profile = SimpleNamespace(id="test", sha256=proof["profile_sha256"], image=proof["image_digest"],
        handlers=(qualification.HANDLER,), qualification={kind: {"algorithms": ["pi05-libero"]}},
        resources=Resources(1, 512, 24576, 1024), gpu_class=SimpleNamespace(memory_mib=24576),
        policy=None, wall_seconds=3600)
    store = AttemptStore(tmp_path / "ledger")
    models = ModelControl(tmp_path, None, SimpleNamespace())
    control = SimpleNamespace(models=models, _owned=lambda key: models._get("models", key),
                              stop=threading.Event(), queue=queue.Queue(), compute_lock=SimpleNamespace())
    executor = SimpleNamespace(store=store, configuration=SimpleNamespace(profiles={"test": profile}, routes={},
                               artifact_backend="pvc", callback_url="https://controller.example",
                               controller_input_root=tmp_path / "inputs", controller_output_root=tmp_path / "outputs"),
                               resolve_profile=lambda *_: profile, wait=lambda attempt_id, **_: store.get(attempt_id))
    executor.frozen_request = AttemptProtocol(store, executor.configuration).frozen_request
    service = SimpleNamespace(executor=executor)
    facade = qualification.ClusterModelQualifications(service)
    calls = []
    output = tmp_path / "sealed"
    output.mkdir()
    member = output / "cluster-qualification.json"
    member.write_text(json.dumps(proof))
    manifest = {"files": [{"path": member.name, **qualification._file_identity(member)}]}
    executor.configuration.controller_input_root.mkdir()
    failed = []
    outage, observed = threading.Event(), threading.Event()

    def verify(runner, handle, attempt, **_):
        if after_failure in {"cache_exhausted", "owner_missing", "owner_changed"}:
            failed.append(handle.attempt_id)
            raise ReplicaCacheStateError("fixture cache cannot safely read a sealed result")
        if after_failure in {"wait", "cache_wait"} and not failed:
            failed.append(handle.attempt_id)
            if after_failure == "cache_wait":
                raise ReplicaCacheStateError("fixture cache index unavailable")
            raise VersionReadUnavailable("first read after worker stop")
        return VerifiedRemoteResult(handle, attempt, {"qualification": proof}, output, manifest)

    def begin(runner, scope, source, handler, invocation, **_):
        assert not calls and source == run_id + "-round-2"
        if after_failure == "cache_before_start":
            raise ReplicaCacheStateError("fixture input cache unavailable before submission")
        if after_failure == "before_start":
            raise VersionReadUnavailable("unable to freeze inputs before submission")
        frozen = executor.frozen_request(handler=handler, profile_id=profile.id,
            payload={"invocation": invocation, "input_subdirectory": "bundles/fixture"})
        if after_failure == "wrong_settings":
            frozen["payload"]["invocation"]["settings"] = {"algorithms": ["unregistered"]}
        attempt = recorded_attempt(store, proof, scope=scope, run_id=source, frozen=frozen)
        calls.append(attempt["attempt_id"])
        return RemoteHandle(runner, attempt)

    copy = VerifiedRemoteResult.copy_file
    def copy_after_outage(verified, name, target, **options):
        if after_failure == "dispatch" and not outage.is_set():
            if not failed:
                failed.append(verified.attempt["attempt_id"])
            observed.set()
            raise VersionReadUnavailable("temporary publication outage")
        if not failed:
            failed.append(verified.attempt["attempt_id"])
            if after_failure != "retry":
                control.stop.set()
            if after_failure == "cache_copy":
                raise ReplicaCacheStateError("fixture cache unavailable during publication")
            raise VersionReadUnavailable("temporary sealed object read")
        assert control._owned(identifier)["validation_stage"] == "publishing"
        return copy(verified, name, target, **options)

    monkeypatch.setattr(RemoteWorkerRunner, "begin", begin)
    monkeypatch.setattr(RemoteWorkerRunner, "verify", verify)
    monkeypatch.setattr(VerifiedRemoteResult, "copy_file", copy_after_outage)
    try:
        prior = recorded_attempt(store, old, run_id=run_id, scope=qualification.SCOPES[kind])
        store.record_qualification(prior["attempt_id"], old)
        model = dict(id=identifier, name="fixture", algorithm="pi05-libero", status="VALIDATING", model_ready=False,
                     cluster_model_kind=kind, cluster_profile_id="test", cluster_profile_sha256=profile.sha256,
                     cluster_image_digest=profile.image, qualification_round=2, previous_qualification_attempt=prior["attempt_id"])
        if kind == "robocasa":
            from local_platform.robocasa_execution.model_registry import PROFILE
            model["execution_profile"] = PROFILE
        models._save("models", model)
        if after_failure in {"cache_exhausted", "owner_missing", "owner_changed"}:
            from fastapi import HTTPException

            retries = []
            control.dispatch_pool = SimpleNamespace(defer_publication=lambda *args: retries.append(args))
            if after_failure != "cache_exhausted":
                result = facade.execute(control, identifier, kind)
                assert result["validation_stage"] == "publishing"
                assert retries[0][2]()
                def lost_owner(_):
                    raise HTTPException(404 if after_failure == "owner_missing" else 409)
                control._owned = lost_owner
                assert not retries[0][2]()
                assert calls == failed and len(calls) == 1
                return

            for expected in range(1, qualification.MAX_PUBLICATION_CACHE_FAILURES + 1):
                result = facade.execute(control, identifier, kind)
                assert result["publication_attempt_id"] == calls[0]
                assert result["publication_cache_failures"] == expected
                if expected == 3:
                    models.db.close()
                    models = ModelControl(tmp_path, None, SimpleNamespace())
                    control.models = models
                    facade = qualification.ClusterModelQualifications(service)
            assert [item[1] for item in retries] == [2, 4, 8, 16, 32]
            assert not retries[-1][2]()
            assert result["status"] == "BLOCKED" and result["validation_stage"] == "failed"
            assert not result["model_ready"] and "缓存" in result["error"]
            assert failed == calls * qualification.MAX_PUBLICATION_CACHE_FAILURES
            assert store.qualification_record(identifier)["attempt_id"] == prior["attempt_id"]
            assert facade.execute(control, identifier, kind) == result
            return
        if after_failure == "dispatch":
            from local_platform.worker_resources import DispatchPool
            independent, published = threading.Event(), threading.Event()
            executor.configuration.dispatch_workers = 1
            capacity = SimpleNamespace(cluster_execution=service, assert_owner=lambda: None)
            def execute(item):
                if item == "independent":
                    independent.set()
                elif facade.execute(control, item, kind)["status"] == "READY":
                    published.set()
            pool = DispatchPool(control.queue, execute, capacity, control.stop, "publishing-fixture")
            control.dispatch_pool = pool
            pool.start()
            try:
                control.queue.put(identifier)
                assert observed.wait(4)
                control.queue.put("independent")
                assert independent.wait(2), "sealed publication occupied the only dispatcher"
                assert control._owned(identifier)["publication_attempt_id"] == calls[0]
                assert store.qualification_record(identifier)["attempt_id"] == prior["attempt_id"]
                outage.set()
                assert published.wait(10)
                assert calls == [store.qualification_record(identifier)["attempt_id"]]
            finally:
                outage.set()
                pool.close()
            return
        if after_failure in {"before_start", "cache_before_start"}:
            with pytest.raises(ReplicaCacheStateError if after_failure == "cache_before_start" else VersionReadUnavailable):
                facade.execute(control, identifier, kind)
            rejected = control._owned(identifier)
            assert rejected["status"] == "REJECTED" and not rejected.get("publication_attempt_id")
            assert not calls and store.qualification_record(identifier)["attempt_id"] == prior["attempt_id"]
            return
        if after_failure == "wrong_settings":
            with pytest.raises(AttemptFenced, match="original accepted work"):
                facade.execute(control, identifier, kind)
            assert not control._owned(identifier).get("publication_attempt_id")
            assert store.qualification_record(identifier)["attempt_id"] == prior["attempt_id"]
            return
        retries = []
        control.dispatch_pool = SimpleNamespace(defer_publication=lambda *args: retries.append(args))
        try:
            result = facade.execute(control, identifier, kind)
            if after_failure in {"retry", "wait", "cache_wait"}:
                assert len(retries) == 1 and retries[0][2]()
                result = facade.execute(control, identifier, kind)
        finally:
            assert control._owned(identifier)["status"] in {"VALIDATING", "READY"}
        if after_failure in {"restart", "cancel", "cache_copy"}:
            assert result["status"] == "VALIDATING" and not result["model_ready"]
            assert result["publication_attempt_id"] == calls[0] and result["validation_stage"] == "publishing"
            assert store.qualification_record(identifier)["attempt_id"] == prior["attempt_id"]
            models.db.close()
            models = ModelControl(tmp_path, None, SimpleNamespace())
            control.models, control.stop = models, threading.Event()
            if after_failure == "restart":
                executor.configuration.callback_url = "https://restored-controller.example"
            facade = qualification.ClusterModelQualifications(service)
            assert facade.submit(control, kind, algorithm="pi05-libero") == result and control.queue.empty()
            if after_failure == "cancel":
                from local_platform.models.native_registry import NativeModelRegistry
                from local_platform.robocasa_execution.model_registry import RoboCasaModelRegistry
                result = NativeModelRegistry.cancel(RoboCasaModelRegistry(SimpleNamespace(
                    models=models, compute_lock=control.compute_lock)), identifier)
                assert result["validation_stage"] == "cancelled"
                assert facade.execute(control, identifier, kind)["status"] == "BLOCKED"
                assert store.qualification_record(identifier)["attempt_id"] == prior["attempt_id"]
                return
            result = facade.execute(control, identifier, kind)
        assert result["status"] == "READY" and result["model_ready"]
        assert failed == calls == [store.qualification_record(identifier)["attempt_id"]]
        assert json.loads(Path(result["qualification_path"]).read_bytes()) == proof
    finally:
        models.db.close()
        store.close()


@pytest.mark.parametrize("kind,bad_request", [
    ("vla", False), ("robotwin", False), ("robocasa", False), ("robotwin", True), ("robocasa", True),
])
def test_retained_ready_model_rotates_only_from_its_registered_proof(tmp_path, monkeypatch, kind, bad_request):
    from local_platform.cluster_execution.models import AttemptConflict
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner, VerifiedRemoteResult
    from local_platform.integration.native_profile import IO_PROFILE
    from importlib import import_module

    if kind == "vla":
        algorithm, benchmark, execution_profile = "pi05-libero", "libero", IO_PROFILE
    else:
        registry = import_module(f"local_platform.{kind}_execution.model_registry")
        algorithm, benchmark, execution_profile = registry.ALGORITHM, kind, registry.PROFILE

    content = tmp_path / "sample"
    content.write_bytes(b"portable qualification fixture")
    old = proof_for(content)
    old["kind"] = kind
    old["model"].update(name="restored model", algorithm=algorithm, benchmark_id=benchmark, execution_profile=execution_profile)
    old["qualification_sha256"] = qualification._digest({k: v for k, v in old.items() if k != "qualification_sha256"})
    retained = {"ref": "artifact://default/80000000-0000-4000-8000-000000000078@1", "sha256": "c" * 64}
    profile = SimpleNamespace(id="test", sha256=old["profile_sha256"], image=old["image_digest"], model_artifact=retained,
                              qualification={kind: {"algorithms": [algorithm]}}, handlers=(qualification.HANDLER,),
                              resources=SimpleNamespace(gpu_memory_mib=24576), gpu_class=SimpleNamespace(memory_mib=24576))
    store = AttemptStore(tmp_path / "ledger")
    models = qualification._MemoryModels(tmp_path / "catalog")
    identifier = old["model_id"]
    control = SimpleNamespace(models=models, _owned=models.model, stop=threading.Event(), queue=queue.Queue(),
                              compute_lock=SimpleNamespace())
    executor = SimpleNamespace(store=store, configuration=SimpleNamespace(routes={}, profiles={profile.id: profile},
                               controller_input_root=tmp_path / "inputs", controller_output_root=tmp_path / "outputs"),
                               resolve_profile=lambda *_: profile)
    facade = qualification.ClusterModelQualifications(SimpleNamespace(executor=executor))
    try:
        previous = recorded_attempt(store, old, run_id="qualification-" + identifier)
        store.record_qualification(previous["attempt_id"], old)
        prior = dict(id=identifier, name="restored model", algorithm=algorithm, benchmark_id=benchmark,
                     execution_profile=execution_profile, status="READY", model_ready=True, cluster_model_kind=kind,
                     cluster_profile_id=profile.id, cluster_image_digest=profile.image, cluster_profile_sha256=profile.sha256,
                     cluster_qualification_sha256=old["qualification_sha256"], retained_model_artifact=retained)
        models._save("models", prior)
        prior_path = facade.directory / identifier / "cluster-qualification.json"
        prior_path.parent.mkdir(parents=True)
        prior_path.write_text(json.dumps(old))
        assert facade.submit(control, kind, algorithm=algorithm) == prior
        assert control.queue.empty()

        profile.sha256, profile.image = "e"*64, "image@sha256:"+"f"*64
        models._save("models", dict(prior, cluster_qualification_sha256="0"*64))
        with pytest.raises(AttemptFenced):
            facade.submit(control, kind, algorithm=algorithm)
        assert control.queue.empty()
        models._save("models", prior)
        pending = facade.submit(control, kind, algorithm=algorithm)
        assert facade.submit(control, kind, algorithm=algorithm) == pending
        assert pending["id"] == identifier and pending["retained_model_artifact"] == retained
        assert pending["qualification_round"] == 2 and pending["status"] == "VALIDATING" and not pending["model_ready"]
        assert control.queue.get_nowait() == identifier and control.queue.empty()
        with pytest.raises(AttemptFenced):
            facade.binding(identifier, profile)

        fresh_manifest = {"id": identifier, "version": 2}
        proof = dict(old, profile_sha256=profile.sha256, image_digest=profile.image, manifest=fresh_manifest if kind == "vla" else None,
                     model={**old["model"], "manifest_sha256": qualification._digest(fresh_manifest),
                            "validation": {"passed": True, "round": 2}})
        proof["qualification_sha256"] = qualification._digest({k: v for k, v in proof.items() if k != "qualification_sha256"})
        output = tmp_path / "qualified-worker"
        output.mkdir()
        member = output / "cluster-qualification.json"
        member.write_text(json.dumps(proof))
        manifest_file = output / "qualification" / "models" / identifier / ("manifest.json" if kind == "vla" else f"{kind}-request.json")
        manifest_file.parent.mkdir(parents=True)
        manifest_file.write_text(json.dumps({"version": 1} if bad_request else fresh_manifest))
        manifest = {"files": [{"path": str(p.relative_to(output)), **qualification._file_identity(p)}
                              for p in (member, manifest_file)]}

        def run(runner, scope, run_id, handler, invocation, *, route, profile, cancelled):
            assert not cancelled() and handler == qualification.HANDLER
            assert invocation["model_id"] == identifier and run_id == f"qualification-{identifier}-round-2"
            attempt = recorded_attempt(store, proof, run_id=run_id)
            # No unrequested worker may replace the existing admission.
            with pytest.raises(AttemptConflict):
                store.record_qualification(attempt["attempt_id"], proof)
            return VerifiedRemoteResult(RemoteHandle(runner, attempt), store.get(attempt["attempt_id"]),
                                        {"qualification": proof}, output, manifest)

        monkeypatch.setattr(RemoteWorkerRunner, "run", run)
        if bad_request:
            with pytest.raises(AttemptFenced, match="Native request"):
                facade.execute(control, identifier, kind)
            assert models.model(identifier)["status"] == "BLOCKED"
            assert store.qualification_record(identifier)["attempt_id"] == previous["attempt_id"]
            assert not list((prior_path.parent / "qualifications").glob("*/*.json"))
            assert json.loads(prior_path.read_bytes()) == old
            return
        current = facade.execute(control, identifier, kind)
        assert current["status"] == "READY" and current["retained_model_artifact"] == retained
        assert current["qualification_round"] == 2 and facade.binding(identifier, profile) == proof
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from local_platform.app.model_api import mount_model_api
        from local_platform.app.http import mount_local_middleware
        from local_platform.execution_errors import VersionReadUnavailable

        app = FastAPI()
        manager = SimpleNamespace(directory=facade.directory.parent, models=models,
                                  cluster_execution=SimpleNamespace(model_qualifications=facade))
        mount_model_api(app, manager, None, None)
        mount_local_middleware(app)
        prior_path.with_name("manifest.json").write_text('{"version":1}')
        prior_path.with_name("validation.json").write_text('{"passed":true,"round":1}')
        url = f"/api/models/{identifier}/artifacts/manifest.json"
        with TestClient(app) as client:
            assert client.get(url).json() == fresh_manifest
            report_url = url.replace("manifest.json", "validation.json")
            assert client.get(report_url).json() == current["validation"]
            models._save("models", dict(current, validation={"passed": False}))
            assert client.get(report_url).status_code == 409
            models._save("models", current)
            _, folder = facade.artifact_binding(current)
            assert folder.name == store.qualification_record(identifier)["attempt_id"]
            if kind != "vla":
                # Historical native publications kept the current request under its original Worker name.
                (folder / "manifest.json").unlink()
                reads = []

                def verify(_runner, handle, attempt):
                    reads.append(attempt["attempt_id"])
                    if len(reads) == 1:
                        raise VersionReadUnavailable("temporary storage outage")
                    return VerifiedRemoteResult(handle, attempt, {"qualification": proof}, output, manifest)

                monkeypatch.setattr(RemoteWorkerRunner, "verify", verify)
                assert client.get(url).status_code == 503
                for _ in range(2):
                    assert client.get(url).content == manifest_file.read_bytes()
                assert reads == [folder.name, folder.name]
                models._save("models", dict(current, cluster_qualification_sha256=old["qualification_sha256"]))
                assert client.get(url).status_code == 409
                models._save("models", current)
            (folder / "manifest.json").write_text('{"version":1}')
            assert client.get(url).status_code == 409
            models._save("models", dict(current, status="REJECTED"))
            assert client.get(url).status_code == 404
            assert client.get(report_url).status_code == 404
            models._save("models", current)
        assert json.loads(prior_path.read_bytes()) == old and store.get(previous["attempt_id"])["state"] == "succeeded"
        assert facade.submit(control, kind, algorithm=algorithm) == current and control.queue.empty()
        with pytest.raises(AttemptFenced):
            store.verify_qualification(identifier, old["qualification_sha256"], profile_sha256=old["profile_sha256"],
                                       image_digest=old["image_digest"])
        with pytest.raises(AttemptConflict):
            store.record_qualification(previous["attempt_id"], old)
        if kind != "vla":
            (folder / "manifest.json").unlink()
            run_id = store.get(folder.name)["run_id"]
            if kind == "robotwin":
                # The registration stays the same, but the run now has a newer fencing token.
                replacement = recorded_attempt(store, proof, run_id=run_id, retry=True)
            else:
                # A new qualification may retain the same manifest bytes while the old download is in progress.
                later = deepcopy(proof)
                later["model"]["validation"]["round"] = 3
                later["qualification_sha256"] = qualification._digest({k: v for k, v in later.items() if k != "qualification_sha256"})
                replacement = recorded_attempt(store, later, run_id=f"qualification-{identifier}-round-3")
                cached = facade.native_manifests.get

                def rotate_on_read(key, load):
                    value = cached(key, load)
                    store.record_qualification(replacement["attempt_id"], later, predecessor=folder.name)
                    return value

                monkeypatch.setattr(facade.native_manifests, "get", rotate_on_read)
            assert replacement["attempt_id"] != folder.name
            assert store.qualification_record(identifier)["attempt_id"] == folder.name
            with TestClient(app) as client:
                assert client.get(url).status_code == 409
            assert reads == [folder.name, folder.name]
    finally:
        store.close()


@pytest.mark.parametrize("changed", ["image_digest", "profile_sha256"])
def test_previous_image_or_profile_ready_proof_is_not_reused(tmp_path, changed):
    source = tmp_path / "input"
    source.write_text("fixture")
    proof = proof_for(source)
    context = SimpleNamespace(envelope={"profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"]})
    context.envelope[changed] = "different"
    with pytest.raises(AttemptFenced, match="different image/profile"):
        qualification.verify_proof(proof, context)


def test_oversize_retained_manifest_has_the_same_download_contract_as_a_local_file(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.app.model_api import mount_model_api
    from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles

    model = {"id": "0123456789abcdef", "status": "READY"}
    domain = DomainFiles(None, tmp_path)
    monkeypatch.setattr(domain, "lookup", lambda *_a, **_kw: [{"size_bytes": 1024**2 + 1}])
    manager = SimpleNamespace(directory=tmp_path, models=SimpleNamespace(model=lambda _: model), domain_files=domain)
    app = FastAPI()
    mount_model_api(app, manager, None, None)
    with TestClient(app) as client:
        response = client.get(f"/api/models/{model['id']}/artifacts/manifest.json")
        assert response.status_code == 409 and "大小限制" in response.json()["detail"]


@pytest.mark.parametrize("kind", ["vla", "robotwin", "robocasa"])
def test_worker_registration_reaches_installation_checks_without_a_receipt_database(tmp_path, monkeypatch, kind):
    from fastapi import HTTPException
    from local_platform.robocasa_execution.model_registry import RoboCasaModelRegistry
    from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry
    from local_platform.vla import control as vla

    def missing(*_):
        raise ValueError("synthetic installation missing")

    context = SimpleNamespace(output=tmp_path, runtime_root=Path(qualification.__file__).resolve().parents[2],
                              envelope={"deadline_seconds": 60, "requirements": {"gpu_memory_mib": 24576}})
    invocation = {"kind": kind, "model_id": "0123456789abcdef", "name": "fixture"}
    if kind == "vla":
        invocation.update(algorithm="pi05-libero", settings={"algorithms": ["pi05-libero"]})
        monkeypatch.setattr(vla, "paths", missing)
    else:
        invocation["settings"] = {key: "fixture" for key in ("binding_path", "model_python", "native_python", "native_source")}
        registry = RoboTwinModelRegistry if kind == "robotwin" else RoboCasaModelRegistry
        monkeypatch.setattr(registry, "_config", missing)
    with pytest.raises((ValueError, HTTPException), match="synthetic installation missing"):
        qualification.run_qualification(invocation, context)


@pytest.mark.parametrize("kind", ["robotwin", "robocasa"])
def test_whole_pipeline_runs_once_inside_one_pod_and_exports_content_not_inode(tmp_path, monkeypatch, kind):
    from importlib import import_module
    module = import_module("local_platform." + kind + "_execution.model_registry")
    events = []
    source = tmp_path / "image-model"
    source.write_bytes(b"synthetic stage fixture")
    output = tmp_path / "output"
    output.mkdir()
    identifier = "0123456789abcdef"

    class Registry:
        def __init__(self, manager):
            self.models, self.settings = manager.models, manager.config()[kind + "_execution"]
            self.processes, self._pending_execution_cleanup = {}, {}

        def submit(self, name, *, _identifier):
            events.append("register")
            value = {"id": _identifier, "status": "VALIDATING"}
            self.models._save("models", value)
            return value

        def execute(self, model_id):
            events.extend(("installation_identity", "native_observation", "checkpoint_forward", "post_identity_check"))
            self.models._save("models", {"id": model_id, "status": "READY"})
            folder = self.models.directory / "models" / model_id
            folder.mkdir(parents=True)
            (folder / (kind + "-qualification.json")).write_text(json.dumps({
                "real_model_forward": True, "input_snapshot": {str(source): {"inode": 12345, "device": 9}}}))

        def binding(self, model_id):
            return {"model_id": model_id, "binding_path": "/old-pod/output/binding.json", "qualification_sha256": "local-stat-proof"}

    monkeypatch.setattr(module, "RoboTwinModelRegistry" if kind == "robotwin" else "RoboCasaModelRegistry", Registry)
    import sqlite3
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: pytest.fail("Pod opened a model database"))
    context = SimpleNamespace(output=output, runtime_root=Path(qualification.__file__).resolve().parents[2],
        envelope={"profile_id": "fixture", "profile_sha256": "a" * 64,
                  "image_digest": "image@sha256:" + "b" * 64, "deadline_seconds": 3600},
        check=lambda: None, report=lambda _: None)
    settings = {key: ".runtimes/test/" + key for key in ("binding_path", "model_python", "native_python", "native_source")}
    result = qualification.run_qualification({"kind": kind, "model_id": identifier, "name": "fixture", "settings": settings}, context)
    proof = result["qualification"]
    assert events == ["register", "installation_identity", "native_observation", "checkpoint_forward", "post_identity_check"]
    assert result["status"] == "succeeded" and result["cleanup_complete"]
    assert "inode" not in json.dumps(proof) and "device" not in json.dumps(proof)
    assert proof["binding"]["binding_path"].startswith(str(context.runtime_root))
    assert proof["input_content"] == [{"path": str(source), **qualification._file_identity(source)}]


def test_cloud_registry_submission_never_probes_controller_runtime(tmp_path, monkeypatch):
    from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry
    profile = SimpleNamespace(id="gpu", sha256="a" * 64, image="worker@sha256:" + "b" * 64,
                              qualification={"robotwin": {}})
    executor = SimpleNamespace(store=SimpleNamespace(directory=tmp_path), resolve_profile=lambda *_: profile,
                               configuration=SimpleNamespace(routes={}))
    facade = qualification.ClusterModelQualifications(SimpleNamespace(executor=executor))
    models = qualification._MemoryModels(tmp_path / "memory")
    registry = object.__new__(RoboTwinModelRegistry)
    registry.models, registry.stop, registry.queue = models, threading.Event(), queue.Queue()
    registry.compute_lock = SimpleNamespace(cluster_execution=SimpleNamespace(model_qualifications=facade))
    monkeypatch.setattr(registry, "_config", lambda: pytest.fail("Controller inspected a native runtime"))
    model = registry.submit("Cloud model")
    assert model["status"] == "VALIDATING" and model["model_ready"] is False
    assert registry.queue.get_nowait() == model["id"]
    assert model["cluster_image_digest"] == profile.image


def test_keyed_qualification_replays_its_own_round_across_api_instances(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack, closing
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.app.model_api import mount_model_api
    from local_platform.models.control import ModelControl
    from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry

    with ExitStack() as stack:
        store = stack.enter_context(closing(AttemptStore(tmp_path / "ledger")))
        profile = SimpleNamespace(id="test", sha256="a" * 64, image="image@sha256:" + "b" * 64,
                                  qualification={"robotwin": {}})
        executor = SimpleNamespace(store=store, configuration=SimpleNamespace(routes={}), resolve_profile=lambda *_: profile)
        facade = qualification.ClusterModelQualifications(SimpleNamespace(executor=executor))
        capacity = SimpleNamespace(cluster_execution=SimpleNamespace(model_qualifications=facade))
        clients = []
        for _ in range(2):
            models = ModelControl(tmp_path, None, capacity)
            stack.callback(models.db.close)
            manager = SimpleNamespace(models=models, directory=tmp_path, compute_lock=capacity)
            app = FastAPI()
            mount_model_api(app, manager, RoboTwinModelRegistry(manager), None)
            clients.append(stack.enter_context(TestClient(app)))
        a, b = clients
        route = "/api/native-models/robotwin/validate"
        key = {"Idempotency-Key": "same-qualification"}
        request = {"name": "Test model"}
        with ThreadPoolExecutor(max_workers=2) as workers:
            accepted = list(workers.map(lambda client: client.post(route, headers=key, json=request), clients))
        assert [reply.status_code for reply in accepted] == [202, 202]
        initial = accepted[0].json()
        identifier = initial["id"]
        assert accepted[1].json()["id"] == identifier
        assert b.post(route, headers=key, json={"name": "Other model"}).status_code == 409
        cancelled = a.post("/api/models/" + identifier + "/cancel-validation")
        assert cancelled.status_code == 200 and cancelled.json()["validation_stage"] == "cancelled"
        assert b.post(route, headers=key, json=request).json() == cancelled.json()

        new_key = {"Idempotency-Key": "deliberate-next-registration"}
        new = a.post(route, headers=new_key, json=request).json()
        assert new["id"] != identifier
        source = tmp_path / "synthetic-input"
        source.write_bytes(b"fixture")
        proof = proof_for(source)
        proof["model_id"] = proof["model"]["id"] = proof["binding"]["model_id"] = new["id"]
        del proof["qualification_sha256"]
        proof["qualification_sha256"] = qualification._digest(proof)
        attempt = recorded_attempt(store, proof)
        store.record_qualification(attempt["attempt_id"], proof)
        ready = dict(new, status="READY", model_ready=True, cluster_qualification_sha256=proof["qualification_sha256"])
        models._save("models", ready)
        assert b.post(route, headers=new_key, json=request).json() == ready
        from local_platform.execution_errors import AttemptFenced
        def stale_release(*args):
            raise AttemptFenced("Sealed release proof was superseded")
        with monkeypatch.context() as patch:
            patch.setattr(facade, "project_registered", stale_release)
            response = a.post(route, headers=new_key, json=request)
            assert response.status_code == 409 and response.headers["Idempotency-Status"] == "terminal"
        models._save("models", dict(ready, cluster_qualification_sha256="0" * 64))
        assert a.post(route, headers=new_key, json=request).status_code == 409
        replacement_key = {"Idempotency-Key": "replace-stale-proof"}
        replacement = b.post(route, headers=replacement_key, json=request)
        assert replacement.status_code == 202
        pending = replacement.json()
        assert pending["status"] == "VALIDATING" and pending["id"] != ready["id"]
        assert a.post(route, headers=replacement_key, json=request).json() == pending
        assert b.post(route, json=request).json() == pending
        assert a.post(route, headers=new_key, json=request).headers["Idempotency-Status"] == "terminal"
        models._save("models", dict(ready, qualification_round=2))
        assert b.post(route, headers=new_key, json=request).status_code == 409
        profile.image = "image@sha256:" + "c" * 64
        assert a.post(route, headers=key, json=request).status_code == 409
        profile.qualification.clear()
        revoked = b.post(route, headers=key, json=request)
        assert revoked.status_code == 409 and "Idempotency-Status" not in revoked.headers
        assert a.post(route, headers={"Idempotency-Key": "new-unconfigured"}, json=request).status_code == 422
        assert models.db.execute("SELECT COUNT(*) FROM qualification_requests").fetchone()[0] == 3
        assert models.db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 3


@pytest.mark.parametrize("conflict", ["pending", "duplicate", "unverifiable"])
def test_restored_registration_conflict_returns_409_without_new_receipt(tmp_path, conflict):
    from contextlib import closing
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.app.model_api import mount_model_api
    from local_platform.models.control import ModelControl
    from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry

    retained = {"ref": "fixture", "sha256": "c" * 64}
    profile = SimpleNamespace(id="test", sha256="a" * 64, image="image@sha256:" + "b" * 64,
                              qualification={"robotwin": {}}, model_artifact=retained)
    with closing(AttemptStore(tmp_path / "ledger")) as store:
        executor = SimpleNamespace(store=store, configuration=SimpleNamespace(routes={}), resolve_profile=lambda *_: profile)
        cluster = SimpleNamespace(executor=executor)
        cluster.model_qualifications = qualification.ClusterModelQualifications(cluster)
        capacity = SimpleNamespace(cluster_execution=cluster)
        models = ModelControl(tmp_path, None, capacity)
        with closing(models.db):
            manager = SimpleNamespace(models=models, directory=tmp_path, compute_lock=capacity)
            app = FastAPI()
            mount_model_api(app, manager, RoboTwinModelRegistry(manager), None)
            with TestClient(app, raise_server_exceptions=False) as client:
                route = "/api/native-models/robotwin/validate"
                response = client.post(route, json={}, headers={"Idempotency-Key": "original"})
                assert response.status_code == 202
                record = dict(response.json(), retained_model_artifact=retained)
                if conflict == "unverifiable":
                    record.update(status="READY", model_ready=True, cluster_qualification_sha256="0" * 64)
                models._save("models", record)
                if conflict == "duplicate":
                    models._save("models", dict(record, id="1234567890abcdef"))
                profile.sha256 = "d" * 64
                for headers in ({"Idempotency-Key": "changed"}, {"Idempotency-Key": "changed"}, {}):
                    response = client.post(route, json={}, headers=headers)
                    assert response.status_code == 409 and "Idempotency-Status" not in response.headers
                    assert response.json()["detail"]
                    if conflict == "unverifiable":
                        assert "资格证明" in response.json()["detail"]
                assert models._get("models", record["id"]) == record
                assert models.db.execute("SELECT COUNT(*) FROM qualification_requests").fetchone()[0] == 1


def test_vla_key_preserves_receipt_when_algorithm_authorization_is_withdrawn(tmp_path):
    from contextlib import closing
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.app.model_api import mount_model_api
    from local_platform.execution_capacity.resources import Resources
    from local_platform.models.control import ModelControl

    profile = SimpleNamespace(id="policy", sha256="a" * 64, image="image@sha256:" + "b" * 64,
                              resources=Resources(1, 512, 24576, 1024), gpu_class=SimpleNamespace(memory_mib=24576),
                              qualification={"vla": {"algorithms": ["pi05-libero"]}})
    with closing(AttemptStore(tmp_path / "ledger")) as store:
        executor = SimpleNamespace(store=store, configuration=SimpleNamespace(routes={}), resolve_profile=lambda *_: profile)
        cluster = SimpleNamespace(executor=executor)
        cluster.model_qualifications = qualification.ClusterModelQualifications(cluster)
        models = ModelControl(tmp_path, None, SimpleNamespace(cluster_execution=cluster))
        app = FastAPI()
        mount_model_api(app, SimpleNamespace(models=models), None, None)
        with closing(models.db), TestClient(app) as client:
            url, key = "/api/models/pretrained/pi05-libero/validate", {"Idempotency-Key": "request"}
            original = client.post(url, headers=key)
            assert original.status_code == 202
            models.pretrained.stop.set()
            assert client.post(url, headers=key).status_code == 503
            models.pretrained.stop.clear()
            profile.qualification["vla"]["algorithms"].clear()
            conflict = client.post(url, headers=key)
            assert conflict.status_code == 409 and "Idempotency-Status" not in conflict.headers
            assert client.post(url, headers={"Idempotency-Key": "other"}).status_code == 422
            assert client.post(url).status_code == 422
            profile.qualification["vla"]["algorithms"].append("pi05-libero")
            assert client.post(url, headers=key).json()["id"] == original.json()["id"]
            assert len(models.list()) == 1
            assert models.db.execute("SELECT count(*) FROM qualification_requests").fetchone()[0] == 1


def test_external_admission_has_separate_fixed_handler_authority(tmp_path):
    source = tmp_path / "fixture"
    source.write_text("not native evidence")
    proof = proof_for(source)
    store = AttemptStore(tmp_path / "ledger")
    try:
        native = recorded_attempt(store, proof)
        with pytest.raises(AttemptFenced, match="managed-validation"):
            store.record_external_validation(native["attempt_id"], "mv_model", "dep_model", "c" * 64)
        external = recorded_attempt(store, proof, handler="service.external_validation", run_id="external")
        store.record_external_validation(external["attempt_id"], "mv_model", "dep_model", "c" * 64)
        fields = {"profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"]}
        assert store.verify_external_validation("mv_model", "dep_model", "c" * 64, **fields)["attempt_id"] == external["attempt_id"]
        with pytest.raises(AttemptFenced, match="no registered"):
            store.verify_external_validation("mv_model", "dep_model", "d" * 64, **fields)
        with pytest.raises(AttemptFenced, match="fixed qualification"):
            store.record_qualification(external["attempt_id"], proof)
    finally:
        store.close()

def test_object_qualification_rejects_historical_or_relocated_model_mount(tmp_path,monkeypatch):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.vla.catalog import observation_fixture,paths

    model_root=tmp_path/"model"
    model_root.mkdir()
    fixed={"ref":"artifact://default/12345678-1234-4234-b123-123456789abc@1","sha256":"c"*64,
           "content_sha256":"d"*64,"size_bytes":3}
    content=model_root/"data"
    content.write_bytes(b"123")
    old=proof_for(content)
    mount={**fixed,"layout_version":1,"mount_root":str(model_root)}
    context=SimpleNamespace(envelope={"profile_sha256":old["profile_sha256"],"image_digest":old["image_digest"],
                             "payload":{"schema":OBJECT_SCHEMA,"model_inputs":fixed}},model_mount=mount)
    with pytest.raises(AttemptFenced,match="read-only"):
        qualification.verify_proof(old,context)
    # This fixture models the read-only mount for path-contract checks. The real Pod checks statvfs independently.
    monkeypatch.setattr(qualification.os,"statvfs",lambda path: SimpleNamespace(f_flag=qualification.os.ST_RDONLY))
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_MODEL_ROOT",str(model_root))
    assert qualification._model_mount(context)==mount
    assert paths("oft-libero10")["checkpoint_dir"]==model_root/"checkpoints/oft-libero10"
    assert observation_fixture(tmp_path)==model_root/"fixtures/libero10-task0-init0.npz"
    with pytest.raises(AttemptFenced,match="different model object"):
        qualification.verify_proof(old,context)
    altered={**old,"model_mount":{**mount,"sha256":"e"*64}}
    with pytest.raises(AttemptFenced,match="different model object"):
        qualification.verify_proof(altered,context)
    context.model_mount=None
    with pytest.raises(AttemptFenced,match="newly frozen"):
        qualification.verify_proof(old,context)


def test_published_model_proof_still_authenticates_attempt_and_hashes_image_files(tmp_path, monkeypatch):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA, digest
    from local_platform.cluster_execution.artifact_store.evaluation_inputs import MODEL_RECEIPT
    from local_platform.native.input_stamp import replica_seal

    model = tmp_path / "model"
    model.mkdir()
    shard = model / "shard"
    shard.write_bytes(b"qualified")
    executable = tmp_path / "runtime"
    executable.write_bytes(b"image file")
    identity = qualification._file_identity
    binding = {"ref": "artifact://default/model@1", "sha256": "c" * 64,
               "content_sha256": digest([{"path": shard.name, **identity(shard)}]),
               "size_bytes": shard.stat().st_size}
    mount = {**binding, "mount_root": str(model), "layout_version": 1}
    receipt = {"directory": str(model), "binding": binding, "seal": replica_seal(model, "model", binding, "/app")}
    (tmp_path / MODEL_RECEIPT).write_text(json.dumps(receipt))
    proof = proof_for(shard)
    proof["input_content"].append({"path": str(executable), **identity(executable)})
    proof["input_content_sha256"] = digest(proof["input_content"])
    proof["model_mount"] = mount
    del proof["qualification_sha256"]
    proof["qualification_sha256"] = digest(proof)

    checked, calls = [], []
    def read_file(path):
        checked.append(path)
        return identity(path)
    def heartbeat(operation, *, evidence):
        calls.append((operation, evidence["qualification"]["qualification_sha256"]))
        return {"cancelled": False}
    monkeypatch.setattr(qualification.os, "statvfs", lambda _: SimpleNamespace(f_flag=qualification.os.ST_RDONLY))
    monkeypatch.setattr(qualification, "_file_identity", read_file)
    envelope = {"profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"],
                "payload": {"schema": OBJECT_SCHEMA, "model_inputs": binding}}
    ctx = SimpleNamespace(envelope=envelope, model_mount=mount, runtime_root=Path("/app"),
                          check=lambda: None, control=SimpleNamespace(call=heartbeat))
    assert qualification.verify_proof(proof, ctx) == proof
    assert calls == [("heartbeat", proof["qualification_sha256"])]
    assert checked == [executable]
    executable.write_bytes(b"changed")
    with pytest.raises(AttemptFenced, match="input bytes changed"):
        qualification.verify_proof(proof, ctx)
