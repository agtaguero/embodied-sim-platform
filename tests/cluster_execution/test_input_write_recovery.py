"""Operator recovery settles one audited write; the controller still owns object GC."""

from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterExecutor, KubernetesClient
from local_platform.cluster_execution.kubernetes import KubernetesTransportUnavailable
from local_platform.migration.__main__ import main
from local_platform.migration.input_write import resolve
from local_platform.persistence.freeze import unclosed_work
from tests.cluster_execution import test_executor as cluster, test_postgres_tasks as tasks

base_rig = cluster.rig
controllers = tasks.controllers


def lose_reply(_manifest):
    raise KubernetesTransportUnavailable("input POST outcome unknown")


def original_namespace(kube):
    kube.objects["namespaces"] = {"tests": {"apiVersion": "v1", "kind": "Namespace",
                                             "metadata": {"name": "tests", "uid": "original-uid"}}}


def cluster_file(directory, controller):
    config = directory / "cluster.json"
    config.write_text(json.dumps({"schema": "sim-platform-cluster.v1", "namespace": "tests",
                                 "callback_url": controller.config.callback_url,
                                 "profiles": [controller.profile.snapshot()],
                                 "volumes": [asdict(v) for v in controller.config.volumes]}))
    return str(config)


def approved(tmp_path, target, **changes):
    evidence = tmp_path / "site-audit.txt"
    evidence.write_text(f"Site audit case 21: the last create of {target['name']} was rejected before forwarding.")
    report = tmp_path / "review.json"
    body = {"schema": "sim-platform-input-write-audit.v1", "target": target,
            "decision": "all-creates-settled-and-object-absent", "reviewer": "test-site",
            "reviewed_at": datetime.now(timezone.utc).isoformat(), "evidence_refs": ["case-21"],
            "evidence_sha256": sha256(evidence.read_bytes()).hexdigest()}
    report.write_text(json.dumps({**body, **changes}))
    return str(report), sha256(report.read_bytes()).hexdigest(), str(evidence)


@pytest.mark.parametrize(("kind", "operation"), [("Secret", "create_secret"), ("ConfigMap", "create_config_map")])
def test_sqlite_cli_resolves_only_the_audited_write_before_freeze(base_rig, tmp_path, monkeypatch, capsys, kind, operation):
    rig = base_rig
    original_namespace(rig.kube)
    monkeypatch.setattr(rig.client, operation, lose_reply)
    with pytest.raises(KubernetesTransportUnavailable):
        cluster.submit(rig)
    attempt, = rig.store.list()
    key = attempt["attempt_id"]
    with pytest.raises(ValueError, match="reclaimed"):
        resolve(rig.store, rig.client, key, kind)
    rig.executor.cancel(key)
    assert not rig.executor.reconcile(key)["objects_cleaned"]
    assert unclosed_work(tmp_path) == {"cluster-attempts.sqlite3/remote_attempts": 1}
    # The outstanding write was recorded by a controller predating the audit column.
    rig.store.db.execute("ALTER TABLE remote_attempts DROP COLUMN input_audit_sha256")
    rig.store.close()
    monkeypatch.setattr(KubernetesClient, "from_configuration", lambda _: rig.client)
    args = ["reconcile-input-write", "--cluster-config", cluster_file(tmp_path, rig), "--sqlite-root", str(tmp_path),
            "--attempt-id", key, "--kind", kind]
    binding = tmp_path / "database-authority.json"
    binding.write_text("{}")
    with pytest.raises(ValueError, match="PostgreSQL file root"):
        main(args)
    binding.unlink()
    main(args)
    target = json.loads(capsys.readouterr().out)["target"]
    assert target["namespace_uid"] == "original-uid" and target["kind"] == kind
    audit = approved(tmp_path, target)
    with pytest.raises(ValueError, match="digest"):
        main([*args, "--apply-audit", audit[0], "0" * 64, audit[2]])
    main([*args, "--apply-audit", *audit])
    assert json.loads(capsys.readouterr().out) == {"attempt_id": key, "audit_sha256": audit[1], "objects_cleaned": False}
    assert unclosed_work(tmp_path)
    with closing(AttemptStore(tmp_path)) as store:
        executor = ClusterExecutor(store, rig.client, rig.config)
        assert executor.reconcile(key)["objects_cleaned"]
    assert not unclosed_work(tmp_path)
    main([*args, "--apply-audit", *audit])
    assert json.loads(capsys.readouterr().out)["objects_cleaned"]
    with pytest.raises(ValueError, match="different audit"):
        main([*args, "--apply-audit", *approved(tmp_path, target, reviewer="another reviewer")])


@pytest.mark.parametrize("fault", ["scope", "namespace", "kind", "fence", "not-settled", "stale",
                                   "no-evidence", "changed-evidence", "appeared"])
def test_inconclusive_site_review_keeps_marker(base_rig, tmp_path, monkeypatch, fault):
    rig = base_rig
    original_namespace(rig.kube)
    monkeypatch.setattr(rig.client, "create_secret", lose_reply)
    with pytest.raises(KubernetesTransportUnavailable):
        cluster.submit(rig)
    key = rig.store.list()[0]["attempt_id"]
    rig.executor.cancel(key)
    target = resolve(rig.store, rig.client, key, "Secret")["target"]
    changes = {}
    if fault == "scope":
        target["attempt_id"] = "attempt-" + "a" * 32
    elif fault == "namespace":
        rig.kube.objects["namespaces"]["tests"]["metadata"]["uid"] = "replacement"
    elif fault == "kind":
        target["kind"] = "ConfigMap"
    elif fault == "fence":
        target["fencing_token"] += 1
    elif fault == "not-settled":
        changes["decision"] = "object-returned-404"
    elif fault == "stale":
        changes["reviewed_at"] = "2000-01-01T00:00:00+00:00"
    elif fault == "no-evidence":
        changes["evidence_refs"] = []
    elif fault == "appeared":
        rig.kube.save("secrets", {"metadata": {"name": target["name"]}})
    audit = approved(tmp_path, target, **changes)
    if fault == "changed-evidence":
        (tmp_path / "site-audit.txt").write_text("different evidence")
    with pytest.raises(ValueError):
        resolve(rig.store, rig.client, key, "Secret", audit)
    assert tuple(rig.store.db.execute("SELECT pending_input,input_audit_sha256,objects_cleaned FROM remote_attempts")
                 .fetchone()) == ("Secret", None, 0)


def test_postgres_review_contends_with_input_writer_and_leaves_gc_to_controller(
        controllers, postgres_credentials, tmp_path, monkeypatch, capsys):
    from local_platform.migration.importer import activate
    from local_platform.migration.reverse import freeze_target
    from local_platform.persistence.freeze import claim_application_root

    first, second = controllers
    credential = postgres_credentials[0]
    activate(credential, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    files = tmp_path / "control-files"
    files.mkdir()
    claim_application_root(files).close()
    original_namespace(first.kube)
    task = tasks.create(first, "audit-recovery").json()
    key = first.store.prepare_queued(first.config.namespace)["attempt_id"]
    monkeypatch.setattr(first.executor.client, "create_config_map", lose_reply)
    with pytest.raises(KubernetesTransportUnavailable):
        first.executor.dispatch_attempt(key)
    assert second.executor.cancel(key)["cleanup_complete"]
    assert not second.executor.reconcile(key)["objects_cleaned"]
    with pytest.raises(RuntimeError, match="pending executions"):
        freeze_target(credential, files)
    args = ["reconcile-input-write", "--credential-file", str(credential),
            "--cluster-config", cluster_file(tmp_path, first), "--attempt-id", key, "--kind", "ConfigMap"]
    main(args)
    target = json.loads(capsys.readouterr().out)["target"]
    audit = approved(tmp_path, target)
    with first.store.input_guard(key) as held:
        assert held
        with pytest.raises(RuntimeError, match="Another controller"):
            main([*args, "--apply-audit", *audit])
    main([*args, "--apply-audit", *audit])
    assert first.store.get(key)["input_audit_sha256"] == audit[1]
    assert first.store.db.execute("SELECT state FROM execution_intents WHERE attempt_id=%s AND operation='GC_OBJECTS'",
                                  (key,)).fetchone()[0] == "PENDING"
    assert second.executor.reconcile(key)["objects_cleaned"]
    assert first.store.db.execute("SELECT state FROM execution_intents WHERE attempt_id=%s AND operation='GC_OBJECTS'",
                                  (key,)).fetchone()[0] == "DONE"
    assert first.api.get(task["status_url"]).json()["status"] == "CANCELLED"
    freeze_target(credential, files)
    assert first.store.db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone()[0] == "FROZEN"
