"""Real PG, versioned S3 and HTTP callbacks with a simulated Kubernetes lifecycle."""

from contextlib import closing
from dataclasses import asdict, replace
import json
from pathlib import Path
import secrets

from fastapi.testclient import TestClient
import httpx
import pytest

from local_platform.app.orchestrator import Orchestrator
from local_platform.app.split_api import create_api
from local_platform.cluster_execution import KubernetesClient
from local_platform.cluster_execution.artifacts import ordinary
from local_platform.cluster_execution.artifact_store.bundles import freeze_inputs
from local_platform.cluster_execution.artifact_store.repository import parse_ref
from local_platform.cluster_execution.artifact_store.worker_io import stage, upload_outputs
from local_platform.cluster_execution.worker import _sealed_completion
from local_platform.migration.importer import activate
from tests.cluster_execution.test_postgres_tasks import worker_finished
from tests.control_plane import test_postgres_artifacts as stores
from tests.control_plane import test_postgres_split as split

objects = stores.objects
api_db = split.api_db
base_rig = split.base_rig


@pytest.mark.parametrize("cancel,failed,large", [(False, False, False), (True, False, False),
                                                 (False, True, False), (False, False, True)])
def test_worker_object_inputs_and_publication_without_shared_controller_disk(
    objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch, cancel, failed, large
):
    exercise_object_worker(objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch,
                           cancel=cancel, failed=failed, large=large)


def test_retiring_one_reviewed_failure_refunds_only_its_confirmed_bytes(
    objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch
):
    exercise_object_worker(objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch,
                           cancel=False, failed=True, large=False, retire=True)


def exercise_object_worker(objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch, *,
                           cancel, failed, large, retire=False, extra_outputs=None, check_reader=None):
    if large:
        monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_LIMIT_BYTES", str(64 * 1024))
    credential, signing = postgres_credentials
    activate(credential, empty=True)
    if retire:
        from local_platform.persistence.postgres import connect
        with connect(credential) as owner_db:
            owner_db.execute("SELECT configure_project_object_quota('default',8388608,33554432)")
    object_config, _ = objects
    cfg, _ = split.split_config(base_rig, tmp_path)
    cfg = replace(cfg, artifact_backend="s3", volumes=(), controller_input_root=None, controller_output_root=None)
    if not cancel:
        from local_platform.cluster_execution.artifact_store.materialize import import_files
        from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
        from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
        from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

        with closing(
            PostgresAttemptStore(tmp_path / "model-import", database=PostgresAttemptDatabase(credential, None))
        ) as ledger:
            store = ArtifactStore(ledger, objects[1])
            receipt = import_files(
                store,
                "default",
                "test-import",
                "model-layout",
                {"checkpoints/synthetic/data.txt": b"fixture"},
                metadata={"type": "synthetic-model-layout"},
            )
            model = {"ref": receipt["ref"], "sha256": store.resolve("default", receipt["ref"])["sha256"]}
            native = None
            if large:
                from tests.generation.test_robocasa_source_package import miniature_source
                _, archive, packing, _ = miniature_source(tmp_path / "registered-source", monkeypatch)
                native_receipt = import_files(store, "default", "test-import", "native-source",
                                              {"runtime-data.zip": archive}, metadata={"type":"registered-demonstrations"})
                native = {key: packing[key] for key in ("layout", "file_count", "expanded_bytes")}
                native.update(ref=native_receipt["ref"], sha256=store.resolve("default", native_receipt["ref"])["sha256"])
        profile = replace(base_rig.profile, model_artifact=model, source_artifact=native)
        cfg = replace(cfg, profiles={profile.id: profile})
    document = asdict(cfg)
    config_file = tmp_path / "object-worker-config.json"
    config_file.write_text(
        json.dumps({**document, "schema": "sim-platform-cluster.v1", "profiles": list(document["profiles"].values())})
    )
    platform_token = secrets.token_hex(32)
    public = {"Authorization": "Bearer " + platform_token}
    for key, value in {
        "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE": object_config,
        "SIM_PLATFORM_ARTIFACT_ALLOW_HTTP": "1",
        "SIM_PLATFORM_CLUSTER_CONFIG": config_file,
        "SIM_PLATFORM_AUTH_TOKEN": platform_token,
        "SIM_PLATFORM_DATA": tmp_path / "api",
        "SIM_PLATFORM_DATABASE_CREDENTIAL_FILE": api_db[0],
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(
        KubernetesClient,
        "from_configuration",
        staticmethod(
            lambda cfg: KubernetesClient(
                "https://kube.example", cfg.namespace, client=httpx.Client(transport=base_rig.kube.transport)
            )
        ),
    )
    with TestClient(create_api()) as api:
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
        monkeypatch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(signing))
        monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "controller-A"))
        with closing(Orchestrator.from_environment()) as owner:
            payload = freeze_inputs(
                owner.executor.artifacts,
                {"dataset/case.json": b'{"i":7}'},
                {"case": {"$input": "dataset/case.json"}},
                storage_mib=1024,
            )
            task_request = {"scope": "test", "run_id": "objects", "handler": "cpu.probe", "payload": payload}
            bad = api.post(
                "/api/v2/tasks",
                headers={**public, "Idempotency-Key": "bad"},
                json={**task_request, "payload": {**payload, "artifact_manifest_sha256": "f" * 64}},
            )
            assert bad.status_code == 422
            redirected = api.post(
                "/api/v2/tasks",
                headers={**public, "Idempotency-Key": "wrong-model"},
                json={**task_request, "payload": {**payload, "model_inputs": {"ref": payload["artifact_ref"]}}},
            )
            assert redirected.status_code == 422
            created = api.post("/api/v2/tasks", headers={**public, "Idempotency-Key": "probe"}, json=task_request)
            assert created.status_code == 202, created.text
            task = created.json()
            owner.reconcile_once()
            task = api.get(task["status_url"], headers=public).json()
            aid = task["current_attempt_id"]
            attempt = owner.executor.store.get(aid)
            job = base_rig.kube.objects["jobs"][attempt["job_name"]]
            pod = base_rig.kube.pod(job, phase="Pending")
            spec = pod["spec"]
            assert all("persistentVolumeClaim" not in v for v in spec["volumes"])
            assert next(v for v in spec["containers"][0]["volumeMounts"] if v["name"] == "execution-inputs")["readOnly"]
            assert not next(v for v in spec["initContainers"][0]["volumeMounts"] if v["name"] == "execution-inputs")[
                "readOnly"
            ]
            token = owner.executor.store.worker_token(aid)
            identity = {"fencing_token": attempt["fencing_token"], "pod_uid": pod["metadata"]["uid"]}
            prefix = "/internal/v1/attempts/" + aid + "/"
            worker = {"Authorization": "Bearer " + token}

            def post(operation, **fields):
                return api.post(prefix + operation, headers=worker, json={**identity, **fields})

            class Connection:
                bootstrap_wait = 60

                def call(self, operation, **fields):
                    response = post(operation, **fields)
                    assert response.status_code == 200, (operation, response.status_code, response.json().get("detail"))
                    return response.json()

            class ActiveWorker:
                def check(self):
                    assert post("heartbeat").status_code == 200

            assert post("stage-inputs", offset=0).status_code == 425
            owner.reconcile_once()
            assert post("stage-inputs", offset=0, pod_uid="unobserved").status_code == 425
            assert post("open-upload", files=[]).status_code == 403
            local = tmp_path / "pod-inputs"
            local.mkdir()
            control = Connection()
            stage(attempt["envelope"], control, local)
            if large:
                native_binding = attempt["envelope"]["payload"]["source_inputs"]
                assert native_binding["ref"] == native["ref"] and native_binding["sha256"] == native["sha256"]
                assert post("stage-inputs", area="source-package", offset=0).json()["manifest_sha256"] == native["sha256"]
                assert (local / "source/prepared/prepared.hdf5").read_bytes() == b"prepared"
                source_mounts = [m for m in pod["spec"]["containers"][0]["volumeMounts"]
                                 if m.get("subPath", "").startswith("source/")]
                assert len(source_mounts) == 5 and all(m["readOnly"] for m in source_mounts)
                assert pod["spec"]["initContainers"][0]["command"][-1] == "local_platform.cluster_execution.artifact_store.worker_io"
                assert not any(m.get("subPath", "").startswith("source/")
                               for m in pod["spec"]["initContainers"][0]["volumeMounts"])
            else:
                assert post("stage-inputs", area="source-package", offset=0).status_code == 403
            if not cancel:
                assert (local / "model/checkpoints/synthetic/data.txt").read_bytes() == b"fixture"
                assert attempt["envelope"]["payload"]["model_inputs"]["ref"] == model["ref"]
                assert post("stage-inputs", area="model", offset=0).json()["manifest_sha256"] == model["sha256"]
            assert ordinary(local, "bundle/files/dataset/case.json").read_bytes() == b'{"i":7}'
            stage(attempt["envelope"], control, local)
            evidence = {
                "schema": "sim-platform-bootstrap.v1",
                "cpu_slots": 1,
                "cpu_quota_slots": 1,
                "memory_limit_mib": 512,
                "gpu_devices": [],
                "cuda_visible_uuids": [],
                "image_digest": base_rig.profile.image,
            }
            pod["status"]["phase"] = "Running"
            grant = post("grant", evidence=evidence)
            assert grant.status_code == 200, grant.text
            assert post("stage-inputs", offset=0).status_code == 403
            data = tmp_path / "pod-output"
            data.mkdir()
            (data / "episode.json").write_bytes(b'{"answer":42}')
            for name, content in (extra_outputs or {}).items():
                target = data / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            if large:
                (data / "trajectory.bin").write_bytes(bytes(range(256)) * 4096)
            if not cancel:
                from types import SimpleNamespace
                from tests.generation.test_generation_dataops import dataset
                dataset(SimpleNamespace(root=tmp_path / "generator", datasets=data / "datasets"))
            result = _sealed_completion(
                data,
                {"cleanup_complete": True, "status": "failed" if failed else "succeeded"},
                attempt["envelope"],
                identity["pod_uid"],
                evidence,
            )
            manifest = json.loads((data / "artifact-manifest.json").read_bytes())
            receipt = upload_outputs(control, ActiveWorker(), data, manifest, result["artifacts"])
            result.update(
                receipt, output_directory=str(Path(cfg.output_root) / "test" / "objects" / aid / identity["pod_uid"])
            )
            artifact, revision = parse_ref(receipt["artifact_ref"], "default")
            route = f"/api/v2/artifacts/{artifact}/revisions/{revision}"
            assert api.get(route, headers=public).status_code == 404
            assert post("complete", result={**result, "artifact_manifest_sha256": "0" * 64}).status_code == 403
            completed = post("complete", result=result)
            assert completed.status_code == 200, completed.text
            assert post("complete", result=result).json() == completed.json()
            assert api.get(route, headers=public).status_code == 404
            if cancel:
                snapshot = api.get(task["status_url"], headers=public).json()
                assert (
                    api.post(
                        task["status_url"] + "/cancel",
                        headers={**public, "Idempotency-Key": "stop"},
                        json={"expected_revision": snapshot["revision"]},
                    ).status_code
                    == 202
                )
                assert post("complete", result=result).status_code == 403
            worker_finished(base_rig, attempt, pod)
        monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "controller-B"))
        with closing(Orchestrator.from_environment()) as standby:
            if failed:
                from local_platform.app.public_dispatch import PublicDispatch
                from local_platform.execution_errors import ClusterExecutionError
                from local_platform.persistence.postgres import connect

                def unavailable(*args, **kwargs):
                    raise OSError("test diagnostic store temporarily unavailable")

                with monkeypatch.context() as scope:
                    scope.setattr(standby.runner, "verify", unavailable)
                    standby.reconcile_once()
                    reader = PublicDispatch(api.app.state.protocol.store, cfg)
                    assert reader.store.get(aid)["cleanup_complete"]
                    assert reader.store.failure_diagnostic(aid) is None
                    with pytest.raises(ClusterExecutionError, match="Cancelled while waiting"):
                        reader.wait(aid, cancelled=lambda: True, timeout=1)
                    with connect(credential) as conn:
                        conn.execute("UPDATE tasks SET finalize_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s",
                                     (task["id"],))
                    with pytest.raises(ClusterExecutionError, match="finalization deadline"):
                        reader.wait(aid, timeout=1)
                    assert api.get(route, headers=public).status_code == 404
            standby.reconcile_once()
            standby.reconcile_once()
            saved = api.get(task["status_url"], headers=public).json()
            events_url = task["status_url"] + "/events"
            page = api.get(events_url, headers=public, params={"limit": 1}).json()
            assert len(page["events"]) == 1
            next_page = api.get(events_url, headers=public, params={"cursor": page["cursor"]}).json()
            assert next_page["events"] and min(e["event_id"] for e in next_page["events"]) > page["cursor"]
            assert api.get(events_url, headers=public, params={"cursor": next_page["cursor"]}).json()["events"] == []

            assert saved["current_attempt_id"] == aid and len(saved["attempts"]) == 1
            assert saved["status"] == ("CANCELLED" if cancel else "FAILED" if failed else "SUCCEEDED"), saved
            with standby.executor.store.unit_of_work(read_only=True):
                db = standby.executor.store.db
                assert db.execute("SELECT count(*) FROM publications WHERE artifact_upload_id IS NOT NULL").fetchone()[
                    0
                ] == int(not cancel and not failed)
            if cancel:
                assert api.get(route, headers=public).status_code == 404
            elif failed:
                assert saved["failure_diagnostic"]["attempt_id"] == aid
                assert reader.wait(aid, timeout=1)["attempt_id"] == aid
                assert saved["failure_diagnostic"]["artifact_ref"] == receipt["artifact_ref"]
                assert api.get(route, headers=public).status_code == 200
                with pytest.raises(KeyError):
                    standby.executor.artifacts.resolve("default", receipt["artifact_ref"])
                # Expired transfer tickets must not discard a verified, diagnostic-only version.
                from local_platform.cluster_execution.artifact_store.garbage import collect_garbage
                with standby.executor.store.unit_of_work():
                    db.execute("UPDATE artifact_uploads SET expires_at=clock_timestamp() WHERE attempt_id=%s", (aid,))
                assert collect_garbage(standby.executor.artifacts)["versions_removed"] == 0
                assert api.get(route, headers=public).status_code == 200
                standby.reconcile_once()
                assert db.execute("SELECT count(*) FROM task_events WHERE event_type='FAILURE_DIAGNOSTIC_VERIFIED'").fetchone()[0] == 1
            else:
                assert api.get(route, headers=public).json()["provenance"]["pod_uid"] == identity["pod_uid"]
                cached = tmp_path / "controller-B" / "object-cache" / artifact / str(revision)
                if large:
                    assert not cached.exists()
                else:
                    assert (cached / "episode.json").read_bytes() == b'{"answer":42}'

        # Both public processes use the restricted API credential and empty, disjoint caches.
        from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner

        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
        monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
        monkeypatch.delenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE")
        monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "public-A"))
        with TestClient(create_api(), headers=public) as first:
            handle = RemoteHandle(RemoteWorkerRunner(first.app.state.cluster_execution),
                                  first.app.state.protocol.store.get(aid))
            if check_reader is not None:
                check_reader(handle.runner, saved)
            if cancel:
                from local_platform.cluster_execution.models import ClusterExecutionError
                with pytest.raises(ClusterExecutionError, match="cancelled"):
                    handle.wait(timeout=2)
                return
            if failed:
                from local_platform.cluster_execution.models import ClusterExecutionError
                with pytest.raises(ClusterExecutionError, match="failed"):
                    handle.wait(timeout=2)
                with handle.wait(timeout=2, allow_failure=True) as verified:
                    assert verified.json("episode.json") == {"answer": 42}
                if retire:
                    from local_platform.cluster_execution.artifact_store.garbage import collect_garbage, expire_failure_diagnostics, retire_diagnostic
                    from local_platform.execution_errors import AttemptConflict
                    with closing(PostgresAttemptStore(tmp_path / "maintenance",
                                 database=PostgresAttemptDatabase(credential, None))) as maintenance:
                        store = ArtifactStore(maintenance, objects[1])
                        preview = retire_diagnostic(store, "default", aid)
                        assert json.loads(json.dumps(preview))["upload_id"] == preview["upload_id"]
                        assert preview["state"] == "SEALED" and preview["bytes"] == sum(f["size_bytes"] for f in preview["files"])
                        assert preview["manifest_sha256"] == saved["failure_diagnostic"]["manifest_sha256"]
                        assert all(f["version_id"] and f["sha256"] for f in preview["files"])
                        with pytest.raises(AttemptConflict, match="checksum"):
                            retire_diagnostic(store,"default",aid,expected_manifest="f"*64)
                        with pytest.raises(AttemptConflict, match="matches"):
                            retire_diagnostic(store,"another-project",aid,expected_manifest=preview["manifest_sha256"])
                        ticket = first.get(route+"/download", params={"path":"episode.json"}, follow_redirects=False)
                        assert ticket.status_code == 307
                        quota_sql = "SELECT charged_bytes FROM project_object_quotas WHERE project_id='default'"
                        charged = maintenance.db.execute(quota_sql).fetchone()[0]
                        assert expire_failure_diagnostics(store) == 0
                        with maintenance.unit_of_work():
                            maintenance.db.execute("UPDATE remote_attempts SET finished_at=clock_timestamp()-interval '8 days' "
                                                   "WHERE attempt_id=%s", (aid,))
                        assert expire_failure_diagnostics(store) == 1
                        for _ in range(2):
                            assert retire_diagnostic(store,"default",aid,expected_manifest=preview["manifest_sha256"])["state"] == "DISCARDED"
                        assert first.get(route).status_code == 404
                        assert httpx.get(ticket.headers["location"],trust_env=False).json() == {"answer":42}
                        assert collect_garbage(store,upload_id=preview["upload_id"])["versions_removed"] == 0
                        assert maintenance.db.execute(quota_sql).fetchone()[0] == charged
                        with maintenance.unit_of_work():
                            maintenance.db.execute("UPDATE artifact_uploads SET expires_at=clock_timestamp() WHERE id=%s",
                                                   (preview["upload_id"],))
                        assert expire_failure_diagnostics(store) == 1
                        assert maintenance.db.execute(quota_sql).fetchone()[0] == charged-preview["bytes"]
                        assert collect_garbage(store,upload_id=preview["upload_id"])["versions_removed"] == 0
                        assert store.resolve("default",model["ref"])["sha256"] == model["sha256"]
                return
            verified = handle.wait(timeout=2)
            run, _ = first.app.state.manager.store.create({"purpose": "environment_smoke_test"}, {}, None)
            verified.copy_file("episode.json", tmp_path / "public-A" / "runs" / run["id"] / "result.json")
            if large:
                target = tmp_path / "public-A" / "runs" / run["id"] / "trajectory.bin"
                verified.copy_file("trajectory.bin", target)
                assert target.read_bytes() == (data / "trajectory.bin").read_bytes()
            generation = first.app.state.generation
            verified.copy_tree("datasets/example", generation.datasets / "example")
            monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "public-B"))
            with TestClient(create_api(), headers=public) as second:
                artifact_url = "/api/runs/" + run["id"] + "/artifacts/result.json"
                downloaded = second.get(artifact_url)
                assert downloaded.status_code == 200 and downloaded.content == b'{"answer":42}'
                if large:
                    ticket = second.get(route + "/download", params={"path": "trajectory.bin"}, follow_redirects=False)
                    assert ticket.status_code == 307
                    archive = httpx.get(ticket.headers["location"], trust_env=False)
                    assert archive.status_code == 200
                    assert archive.content == bytes(range(256)) * 4096
                url = "/api/datasets/example"
                assert second.get(url).json()["accepted_episodes"] == 1
                assert [m["id"] for m in second.get("/api/datasets").json()["items"]] == ["example"]
                preview = first.get(url + "/deletion-preview").json()
                assert second.get(url + "/deletion-preview").json() == preview
                assert preview["can_delete"] and preview["file_count"] == 3
                with generation._export_lease("example"):
                    assert second.get(url + "/deletion-preview").json()["can_delete"] is False
                body = {"preview_sha256": preview["preview_sha256"], "confirm_dataset_id": "example"}
                assert second.request("DELETE", url, json=body).status_code == 200
                assert first.get(url).status_code == 404
                assert first.get("/api/datasets").json()["items"] == []
                assert first.get(route).status_code == 200
                assert first.app.state.protocol.store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
