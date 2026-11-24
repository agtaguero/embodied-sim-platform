from contextlib import closing
from hashlib import sha256
import json
from uuid import uuid4

import pytest

from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.materialize import import_files
from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from tests.control_plane import test_postgres_artifacts as fixtures

base_rig = fixtures.base_rig
controllers = fixtures.controllers
objects = fixtures.objects
api_db = fixtures.api_db


@pytest.fixture
def destination(postgres_credentials, tmp_path):
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from local_platform.migration.owner_archives import grant_owner_importer

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    role = "owner_restore_" + uuid4().hex
    with connect(owner) as admin:
        authority = admin.execute("SELECT instance_id::text FROM domain_authority WHERE singleton").fetchone()[0]
        admin.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            grant_owner_importer(owner, role)
            path = tmp_path / "maintenance-connection"
            path.write_text(make_conninfo(owner.read_text().strip(), options="-c role=" + role))
            path.chmod(0o600)
            with connect(path) as db:
                yield db, authority
        finally:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def archive(store, identifier, members, *, actor="owner-catalog-migration"):
    fixed = sha256(b"independent catalogue").hexdigest()
    digest = sha256(b"fixed source members").hexdigest()
    upload = import_files(store, "default", actor, f"owner-archive:{identifier}:{fixed}", members,
                          metadata={"source": "independent-owner-backup", "registered_id": identifier, "source_sha256": digest})
    revision = store.resolve("default", upload["ref"])
    return fixed, {"id": identifier, "ref": upload["ref"], "source_sha256": digest, "manifest_sha256": revision["sha256"]}


def test_fixed_archive_cold_read_is_scoped_retryable_and_respects_deletion(
    destination, controllers, objects, tmp_path, api_db
):
    from psycopg import errors
    from local_platform.migration.owner_archives import bind_dataset_archive, lock_owner_catalogue, retain_document

    db, authority = destination
    store = ArtifactStore(controllers[0].store, objects[1])
    dataset = "dataset-test-retained"
    members = {"manifest.json": b'{"fixed":true}', "episodes/sample.npz": b"episode", "records/generation/job.json": b"{}"}
    fixed, receipt = archive(store, dataset, members)
    with db.transaction():
        with pytest.raises(ValueError, match="destination"):
            lock_owner_catalogue(db, uuid4())
        lock_owner_catalogue(db, authority)
        assert bind_dataset_archive(db, dataset, fixed, receipt)
        assert not bind_dataset_archive(db, dataset, fixed, receipt)
        with pytest.raises(ValueError, match="different frozen archive"):
            bind_dataset_archive(db, dataset, "0"*64, receipt)
    assert not db.execute("SELECT has_table_privilege(current_user,'tasks','INSERT')").fetchone()[0]
    with closing(connect(api_db[0])) as api:
        assert not api.execute("SELECT has_table_privilege(current_user,'restored_dataset_archives','INSERT')").fetchone()[0]
    files = DomainFiles(ArtifactStore(controllers[1].store, objects[1]), tmp_path / "clean")
    root = files.root / "datasets" / dataset
    assert files.hydrate(root / "manifest.json") == [root / "manifest.json"]
    assert (root / "manifest.json").read_bytes() == members["manifest.json"]
    assert files.lookup(f"datasets/{dataset}/records", tree=True) == []
    assert len(files.lookup(f"datasets/{dataset}", tree=True)) == 2
    other = "dataset-other-owner"
    _, wrong = archive(store, other, members, actor="another-owner")
    with pytest.raises(errors.RaiseException, match="operator import"), db.transaction():
        bind_dataset_archive(db, other, fixed, wrong)
    with db.transaction():
        assert retain_document(db, "dataset-deletions", dataset + ".json", b'{"status":"deleted"}')
    assert not files.lookup(f"datasets/{dataset}", tree=True)


def test_restored_model_keeps_identity_and_requires_destination_qualification(destination, controllers, objects):
    from local_platform.migration.owner_archives import lock_owner_catalogue, restore_model_registration

    db, authority = destination
    store = ArtifactStore(controllers[0].store, objects[1])
    identifier = "1234567890abcdef"
    source = json.dumps(dict(id=identifier, name="LIBERO sample", algorithm="pi05-libero", benchmark_id="libero",
        execution_profile="libero-raw-two-camera-v1", model_kind="vision_language_action", created_at="2026-11-22",
        io_profile_id="libero-raw-two-camera-v1", status="READY", runtime={"python":"/old/env"}, validation={"real_model_forward":True})).encode()
    fixed, receipt = archive(store, identifier, {"registration/model.json":source})
    with db.transaction():
        lock_owner_catalogue(db, authority)
        assert restore_model_registration(db, identifier, source, fixed, receipt)
        assert not restore_model_registration(db, identifier, source, fixed, receipt)
        with pytest.raises(ValueError, match="original registration"):
            restore_model_registration(db, identifier, source + b" ", fixed, receipt)
        current = json.loads(db.execute("SELECT payload FROM sim_models.models WHERE id=%s", (identifier,)).fetchone()[0])
    assert current["id"] == identifier and current["status"] == "BLOCKED" and not current["model_ready"]
    assert current["validation"] is None and "runtime" not in current
    assert current["retained_model_artifact"] == {"ref": receipt["ref"], "sha256":receipt["manifest_sha256"]}


def test_matching_profile_reregisters_once_across_postgres_api_replicas(
    destination, controllers, objects, api_db, monkeypatch, tmp_path
):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    import queue
    import threading
    from types import SimpleNamespace
    from local_platform.integration.native_profile import IO_PROFILE
    from local_platform.migration.owner_archives import lock_owner_catalogue, restore_model_registration
    from local_platform.models.cluster_qualification import ClusterModelQualifications
    from local_platform.models.control import ModelControl
    from local_platform.persistence.domain import connect_domain

    db, authority = destination
    store = ArtifactStore(controllers[0].store, objects[1])
    identifier = "0123456789abcdef"
    source = json.dumps(dict(id=identifier, name="Enrolled LIBERO", created_at="2026-06-03", algorithm="pi05-libero",
        benchmark_id="libero", execution_profile=IO_PROFILE, io_profile_id=IO_PROFILE, model_kind="vision_language_action")).encode()
    fixed, receipt = archive(store, identifier, {"registration/model.json":source})
    with db.transaction():
        lock_owner_catalogue(db, authority)
        restore_model_registration(db, identifier, source, fixed, receipt)
    bound = {"ref":receipt["ref"], "sha256":receipt["manifest_sha256"]}
    profile = SimpleNamespace(id="enrolled", sha256="a"*64, image="worker@sha256:"+"b"*64, model_artifact=bound,
                              qualification={"vla":{"algorithms":["pi05-libero"]}}, gpu_class=SimpleNamespace(memory_mib=24576),
                              resources=SimpleNamespace(gpu_memory_mib=24576))
    service = SimpleNamespace(executor=SimpleNamespace(store=SimpleNamespace(directory=tmp_path),
                              configuration=SimpleNamespace(routes={}, artifact_backend="s3"), resolve_profile=lambda *_:profile))
    facade = ClusterModelQualifications(service)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND","postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE",str(api_db[0]))
    with ExitStack() as stack:
        replicas = []
        for _ in range(2):
            registry = object.__new__(ModelControl)
            registry.lock = threading.RLock()
            registry.db = stack.enter_context(closing(connect_domain(tmp_path / "unused", "models")))
            replicas.append(SimpleNamespace(models=registry, stop=threading.Event(), queue=queue.Queue(),
                                            compute_lock=SimpleNamespace(public_admission=True)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda r:facade.submit(r,"vla",algorithm="pi05-libero"),replicas))
        assert {r['id'] for r in responses} == {identifier}
        assert all(r["qualification_round"] == 1 for r in responses)
        profile.sha256 = "e" * 64
        with pytest.raises(ValueError, match="pending qualification"):
            facade.submit(replicas[1], "vla", algorithm="pi05-libero")
        failed = dict(responses[0], status="REJECTED", validation_stage="failed", error="worker stopped")
        failed.pop("qualification_round")  # A worker created before round numbers were recorded.
        with replicas[0].models.db:
            replicas[0].models._save("models", failed)
        with ThreadPoolExecutor(max_workers=2) as pool:
            retried = list(pool.map(lambda r:facade.submit(r,"vla",algorithm="pi05-libero"),replicas))
        assert {r['id'] for r in retried} == {identifier}
        assert all(r["qualification_round"] == 2 and r["cluster_profile_sha256"] == profile.sha256 for r in retried)
        # A late transport error from round two cannot reject the newly requested third round.
        from local_platform.cluster_execution.runner import RemoteWorkerRunner
        replicas[0]._owned = lambda key: replicas[0].models._get("models", key)
        profile.handlers = ("service.model_qualification",)
        service.executor.configuration.profiles = {profile.id: profile}
        def interrupted(runner, scope, source, handler, invocation, *, route, profile, cancelled):
            assert source == f"qualification-{identifier}-round-2" and not cancelled()
            replicas[1].models._save("models", dict(retried[0], status="REJECTED", validation_stage="cancelled"))
            assert facade.submit(replicas[1], "vla", algorithm="pi05-libero")["qualification_round"] == 3
            assert cancelled()
            raise ConnectionError("old remote qualification stopped")
        monkeypatch.setattr(RemoteWorkerRunner, "run", interrupted)
        with pytest.raises(ConnectionError, match="old remote"):
            facade.execute(replicas[0], identifier, "vla")
        latest = replicas[0]._owned(identifier)
        assert (latest["id"], latest["status"], latest["qualification_round"]) == (identifier, "VALIDATING", 3)
    assert {r["id"] for r in responses} == {identifier}
    assert all(r["status"] == "VALIDATING" and r["retained_model_artifact"] == bound for r in responses)
    assert db.execute("SELECT count(*) FROM sim_models.models").fetchone() == (1,)


def test_workbench_catalogue_displays_fixed_inputs_without_granting_qualification(
    destination, controllers, objects, monkeypatch
):
    from types import SimpleNamespace
    from local_platform.models.cluster_qualification import ClusterModelQualifications
    from local_platform.vla import control
    from local_platform.vla.installation_catalog import catalog
    from local_platform.vla.artifacts import expected_installation
    from local_platform.integration.native_profile import IO_PROFILE

    store = ArtifactStore(controllers[0].store, objects[1])
    identifier = "0123456789abcdef"
    members = {"checkpoints/pi05-libero/installation.json":b"{}", "fixtures/libero10-task0-init0.npz":b"fixture",
               "fixtures/libero10-task0-init0.json":b"{}"}
    members.update({"checkpoints/pi05-libero/" + name: b"test member" for name in expected_installation("pi05-libero")["files"]})
    _, receipt = archive(store, identifier, members)
    bound = {"ref":receipt["ref"], "sha256":receipt["manifest_sha256"]}
    profile = SimpleNamespace(qualification={"vla":{"algorithms":["pi05-libero"]}}, model_artifact=bound,
          sha256="a"*64, image="test@sha256:"+"b"*64, resources=SimpleNamespace(gpu_memory_mib=24576), gpu_class=SimpleNamespace(memory_mib=24576))
    executor = SimpleNamespace(store=store.ledger, artifacts=store, configuration=SimpleNamespace(routes={},artifact_backend="s3"),
                               resolve_profile=lambda *_:profile)
    cluster = SimpleNamespace(executor=executor)
    cluster.model_qualifications = ClusterModelQualifications(cluster)
    previous = dict(id=identifier, model_kind="vision_language_action", algorithm="pi05-libero", status="READY",
                    retained_model_artifact=bound, benchmark_id="libero", execution_profile=IO_PROFILE, io_profile_id=IO_PROFILE)
    registry = SimpleNamespace(compute_lock=SimpleNamespace(cluster_execution=cluster), models=SimpleNamespace(list=lambda:[previous]))
    monkeypatch.setattr(control,"paths",lambda *_:pytest.fail("The public API tried to locate workstation weights"))
    items = {r["key"]:r for r in catalog(registry)}
    assert items["pi05-libero"]["status"] == "STAGED" and items["pi05-libero"]["validated_installation_matches"] is False
    assert items["pi05-libero"]["installed_bytes"] == sum(map(len,members.values()))
    assert items["pi05-libero"]["input_revision"] == receipt["ref"]
    assert items["oft-libero10"]["installation_status"] == "NOT_INSTALLED"
    profile.model_artifact = dict(bound, sha256="f"*64)
    invalid = {r["key"]:r for r in catalog(registry)}
    assert invalid["pi05-libero"]["installation_status"] == "NOT_INSTALLED"


def test_only_one_rotated_qualification_can_replace_the_registered_postgres_attempt(controllers, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced
    from local_platform.cluster_execution.store import AttemptStore
    from local_platform.models.cluster_qualification import _digest
    from tests.cluster_execution.test_model_qualification import proof_for, recorded_attempt

    # Exercise the shared proof repository on two real PG connections. The test
    # creates private synthetic completed attempts and never opens a model file.
    stores = [AttemptStore(tmp_path, database=c.store.database) for c in controllers]
    fixture = tmp_path / "observation"
    fixture.write_bytes(b"portable fixture")
    old = proof_for(fixture)
    first = "qualification-" + old["model_id"]
    previous = recorded_attempt(stores[0], old, run_id=first)["attempt_id"]
    stores[0].record_qualification(previous, old)

    def candidate(store, n):
        proof = dict(old, profile_sha256=str(n)*64)
        proof["qualification_sha256"] = _digest({k: v for k, v in proof.items() if k != "qualification_sha256"})
        return recorded_attempt(store, proof, run_id=f"{first}-round-{n}")["attempt_id"], proof

    samples = [candidate(stores[0], 2), candidate(stores[1], 3)]
    def publish(index):
        attempt, proof = samples[index]
        try:
            stores[index].record_qualification(attempt, proof, predecessor=previous)
        except AttemptConflict:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, range(2)))
    assert sorted(results) == [False, True]
    attempt, proof = samples[results.index(True)]
    fields = {"profile_sha256": proof["profile_sha256"], "image_digest": proof["image_digest"]}
    assert stores[1].verify_qualification(proof["model_id"], proof["qualification_sha256"], **fields)["attempt_id"] == attempt
    stores[1].record_qualification(attempt, proof, predecessor=previous)
    with pytest.raises(AttemptFenced):
        stores[0].record_qualification(previous, old, predecessor=attempt)
    assert stores[0].get(previous)["state"] == "succeeded"
