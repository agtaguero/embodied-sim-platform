from datetime import datetime
from types import SimpleNamespace
import threading

import pytest

from local_platform.generation_control import cluster_catalog as catalog
from local_platform.cluster_execution.models import AttemptFenced


def setup_catalog(tmp_path, monkeypatch, *, changed=False):
    from local_platform.generation import catalog as recipes
    declared = [{'id': name, 'provider': provider, 'task_id': name, 'benchmark_id': 'libero',
                 'method': 'SOURCE_REPLAY'} for name, provider in [('one', 'a'), ('two', 'b'), ('three', 'c')]]
    profiles = {name: SimpleNamespace(id=name, sha256=name + '-sha', image=name + '-image') for name in ('first', 'second')}
    routes = {'generation.a': 'first', 'generation.b': 'first', 'generation.c': 'second'}
    cluster = SimpleNamespace(executor=SimpleNamespace(configuration=SimpleNamespace(profiles=profiles, routes=routes)))
    cluster.profile_for = lambda handler, *, route: profiles[routes[route]]
    service = SimpleNamespace(manager=SimpleNamespace(directory=tmp_path, cluster_execution=cluster), stop=threading.Event())
    monkeypatch.setattr(recipes, 'recipe_definitions', lambda: [(row, None) for row in declared])
    monkeypatch.setattr(recipes, 'ACTIVE_BENCHMARKS', ['libero'])
    monkeypatch.setattr(recipes, 'manifest', lambda _: {'tasks': declared})
    monkeypatch.setattr('local_platform.generation.native_validation.read_evidence', lambda *a: None)
    calls = []
    class Runner:
        def __init__(self, actual):
            assert actual is cluster
        def run(self, scope, identifier, handler, invocation, *, route, cancelled):
            assert scope == 'generation_catalog' and handler == 'generation.catalog'
            assert not cancelled()
            profile = cluster.profile_for(handler, route=route)
            calls.append((profile.id, invocation['recipe_ids']))
            value = {'cluster': {'image_digest': 'changed' if changed else profile.image, 'profile_sha256': profile.sha256},
                     'worker_code_sha256': 'worker-sha', 'catalog': {'items': [
                         {**row, 'identity_sha256': row['id'] + '-identity', 'dependencies_ready': True,
                          'available': True, 'validation_evidence': {'old_image': True}}
                         for row in declared if row['id'] in invocation['recipe_ids']]}}
            from tests.cluster_execution.sealed_result import worker_result
            pin = (tmp_path / "catalog-reader").open("ab")
            service.held_pins.append(pin)
            def assert_current(**_):
                if identifier in service.retired_scans:
                    raise AttemptFenced("catalog scan was superseded")
            service.scan_ids.append(identifier)
            return worker_result(value, pin=pin, handle=SimpleNamespace(
                attempt_id=identifier, assert_current=assert_current, cleanup_inputs=lambda: None))
    service.held_pins, service.scan_ids, service.retired_scans = [], [], set()
    monkeypatch.setattr(catalog, 'RemoteWorkerRunner', Runner)
    return service, calls


def test_catalog_groups_images_and_never_reuses_old_image_admission(tmp_path, monkeypatch):
    service, calls = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    result = reader.load(None, None)
    assert all(pin.closed for pin in service.held_pins)
    assert calls == [('first', ['one', 'two']), ('second', ['three'])]
    assert all(not row['available'] and row['validation_evidence'] is None for row in result['items'])
    assert result['coverage'][0]['validated_source_replay_tasks'] == 0
    reader.close()
    with pytest.raises(RuntimeError, match='closed'):
        reader.load(None, None)


def test_partial_catalog_recovers_on_normal_read_without_saving_a_false_success(tmp_path, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation_control.display import DisplayStore, DurableCatalogDisplay, digest
    from datetime import datetime, timezone
    from tests.generation.test_generation_display import settled

    service, scans = setup_catalog(tmp_path, monkeypatch)
    clock = [0.]
    unavailable = {"two"}
    reads = []

    def evidence(_, recipe, identity):
        reads.append(recipe)
        if recipe in unavailable:
            raise VersionReadUnavailable("temporary fixed-version read")
        return {"identity_sha256": identity}

    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    directory = tmp_path / "display"

    def display():
        return DurableCatalogDisplay(catalog.ClusterCatalogReader(service), lambda: catalog.catalog_context(service),
                                     directory, ttl_seconds=10, clock=lambda: clock[0])

    cache = display()
    try:
        partial = settled(cache, timeout=15)
        assert {r["id"] for r in partial["items"] if r["available"]} == {"one", "three"}
        assert partial["catalog_status"]["stale"] and partial["catalog_status"]["error"]
        assert partial["catalog_status"]["checked_at"] is None
        assert not (directory / "last-success.json").exists()
        before = list(reads)
        for _ in range(3):
            assert not cache.read()["catalog_status"]["refreshing"]
        assert reads == before
        original_scans = list(scans)
        assert len(original_scans) == 2
        for _ in range(2):
            clock[0] += 11
            current = settled(cache)
            assert current["catalog_status"]["error"] and not (directory / "last-success.json").exists()
            assert scans == original_scans
        assert reads == before + ["two", "two"]
        unavailable.clear()
        clock[0] += 11
        recovered = settled(cache)
        assert all(r["available"] for r in recovered["items"])
        assert recovered["catalog_status"]["state"] == "ready"
        assert reads == before + ["two", "two", "two"] and scans == original_scans
        assert recovered["catalog_status"]["cached"]
        assert recovered["coverage"][0]["validated_source_replay_tasks"] == 3
        assert (directory / "last-success.json").is_file()
    finally:
        cache.close()
    restarted = display()
    try:
        before = list(reads)
        assert all(r["available"] for r in settled(restarted)["items"])
        assert reads == before
    finally:
        restarted.close()
    # The previous writer labeled the partial row unverified and wrote it as a success.
    directory = tmp_path / "previous-version"
    historical = {k: partial[k] for k in ("schema_version", "items", "coverage")}
    next(row for row in historical["items"] if row["id"] == "two")["validation_status"] = "unverified"
    DisplayStore(directory).write(digest(catalog.catalog_context(service)), historical, datetime.now(timezone.utc).isoformat())
    previous = display()
    try:
        assert all(r["available"] for r in settled(previous)["items"])
        assert len(reads) > len(before)
    finally:
        previous.close()


@pytest.mark.parametrize("retire", ["before", "during"])
def test_partial_catalog_rechecks_worker_ownership_without_admitting_new_work(tmp_path, monkeypatch, retire):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation_control.display import DurableCatalogDisplay
    from tests.generation.test_generation_display import settled

    service, scans = setup_catalog(tmp_path, monkeypatch)
    clock = [0.]
    def evidence(_, recipe, identity):
        if recipe == "two":
            if clock[0] == 0:
                raise VersionReadUnavailable("fixture unavailable fixed version")
            if retire == "during":
                service.retired_scans.add(service.scan_ids[0])
        return {"identity_sha256": identity}

    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    cache = DurableCatalogDisplay(catalog.ClusterCatalogReader(service), lambda: catalog.catalog_context(service),
                                 tmp_path / "display", ttl_seconds=10, clock=lambda: clock[0])
    try:
        assert settled(cache)["catalog_status"]["error"] == catalog.EVIDENCE_UNAVAILABLE
        if retire == "before":
            service.retired_scans.add(service.scan_ids[0])
        clock[0] = 11
        snapshot = settled(cache)
        assert snapshot["catalog_status"]["error"] == catalog.CATALOG_SOURCE_RETIRED
        assert not next(row for row in snapshot["items"] if row["id"] == "two")["available"]
        assert len(scans) == 2 and not (tmp_path / "display" / "last-success.json").exists()
        cache.read(refresh=True)
        assert all(row["available"] for row in settled(cache)["items"])
        assert len(scans) == 4
    finally:
        cache.close()


@pytest.mark.parametrize("retire", ["replaced", "forgotten"])
def test_partial_catalog_reuses_new_shared_receipts_without_admitting_work(tmp_path, monkeypatch, retire):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation_control.display import DurableCatalogDisplay
    from tests.generation.test_generation_display import settled

    service, scans = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    cluster = service.manager.cluster_execution
    clock = [0.]
    attempts, values, current, reads = {}, {}, {}, []
    stamp = "2026-11-25T12:00:00+00:00"

    def publish(profile, invocation, suffix):
        attempt_id = profile.id + suffix
        attempts[attempt_id] = {"scope": "generation_catalog", "envelope": {
            "handler": "generation.catalog", "image_digest": profile.image}, "attempt_id": attempt_id}
        values[attempt_id] = {"cluster": {"image_digest": profile.image, "profile_sha256": profile.sha256},
            "worker_code_sha256": "shared-code", "catalog": {"items": [
                {"id": name, "task_id": name, "benchmark_id": "libero", "method": "SOURCE_REPLAY",
                 "identity_sha256": name + "-identity", "dependencies_ready": True}
                for name in invocation["recipe_ids"]]}}
        current[profile.id] = attempt_id

    def observe(scope, handler, invocation, *, route, start, **_):
        profile = cluster.profile_for(handler, route=route)
        if profile.id not in current:
            assert start
            publish(profile, invocation, "-original")
        reads.append(start)
        attempt_id = current[profile.id]
        return {"attempt_id": attempt_id, "checked_at": stamp}, values[attempt_id]

    class Handle:
        def __init__(self, _, attempt):
            self.attempt_id = attempt["attempt_id"]

        def assert_current(self, *, require_completed):
            assert require_completed
            if self.attempt_id not in current.values():
                raise AttemptFenced("peer published a newer catalog attempt")

    def evidence(_, recipe, identity):
        if clock[0] == 0 and recipe == "two":
            raise VersionReadUnavailable("temporary evidence read")
        return {"identity_sha256": identity}

    monkeypatch.setattr(catalog, "RemoteHandle", Handle)
    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    cluster.executor.configuration.immutable_input_identity = lambda _: "image-owned"
    cluster.display_probes = SimpleNamespace(store=attempts, runner=None, observe=observe)
    cache = DurableCatalogDisplay(reader, lambda: catalog.catalog_context(service), tmp_path / "display",
                                  ttl_seconds=10, clock=lambda: clock[0])
    try:
        assert settled(cache)["catalog_status"]["error"] == catalog.EVIDENCE_UNAVAILABLE
        if retire == "forgotten":
            reader._partial_handles.clear()
        first = cluster.executor.configuration.profiles["first"]
        publish(first, {"recipe_ids": ["one", "two"]}, "-peer")
        clock[0] = 11
        recovered = settled(cache)
        assert recovered["catalog_status"]["state"] == "ready"
        assert recovered["catalog_status"]["checked_at"] == stamp
        assert all(row["available"] for row in recovered["items"])
        assert reads == [True, True, False, False] and not scans
    finally:
        cache.close()


def test_partial_evidence_recovery_preserves_the_explicit_refresh_failure(tmp_path, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation_control.display import DurableCatalogDisplay
    from tests.generation.test_generation_display import settled

    service, scans = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    clock, refresh_failed = [0.], [True]
    stamp = "2026-11-25T12:00:00+00:00"
    reason = "目标镜像目录扫描失败"
    read_display = reader.read_display

    def evidence(_, recipe, identity):
        if clock[0] == 0 and recipe == "two":
            raise VersionReadUnavailable("temporary fixed version read")
        return {"identity_sha256": identity}

    def read(*, refresh):
        if refresh and refresh_failed[0]:
            raise OSError(reason)
        value = read_display(refresh=refresh)
        return value if refresh else dict(value, reused_worker_checked_at=stamp)

    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    monkeypatch.setattr(reader, "read_display", read)
    cache = DurableCatalogDisplay(reader, lambda: catalog.catalog_context(service), tmp_path / "display",
                                  ttl_seconds=10, clock=lambda: clock[0])
    try:
        assert settled(cache)["catalog_status"]["checked_at"] is None
        cache.read(refresh=True)
        assert settled(cache)["catalog_status"]["error"] == reason
        clock[0] = 11
        recovered = settled(cache)
        status = recovered["catalog_status"]
        assert all(row["available"] for row in recovered["items"]) and len(scans) == 2
        assert status["checked_at"] == stamp and status["cached"] and status["stale"]
        assert status["state"] == "error" and status["error"] == reason
        refresh_failed[0] = False
        cache.read(refresh=True)
        status = settled(cache)["catalog_status"]
        assert status["state"] == "ready" and status["error"] is None and status["checked_at"] != stamp
    finally:
        cache.close()


def test_explicit_refresh_receipt_finishes_a_partial_scan_and_clears_prior_failure(tmp_path, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation_control.display import DurableCatalogDisplay
    from tests.generation.test_generation_display import settled

    service, _ = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    read_display = reader.read_display
    entered, release = threading.Event(), threading.Event()
    mode = ["fail"]

    def evidence(_, recipe, identity):
        if mode[0] == "partial" and recipe == "two":
            raise VersionReadUnavailable("synthetic unreadable evidence")
        return {"identity_sha256": identity}

    def read(*, refresh):
        if refresh:
            if mode[0] == "fail":
                raise OSError("old scan failure")
            entered.set()
            assert release.wait(3)
        return read_display(refresh=refresh)

    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    monkeypatch.setattr(reader, "read_display", read)
    context = lambda: catalog.catalog_context(service)
    cache = DurableCatalogDisplay(reader, context, tmp_path / "display")
    peer = DurableCatalogDisplay(catalog.ClusterCatalogReader(service), context, tmp_path / "peer")
    try:
        initial = settled(cache)
        accepted = cache.read(refresh=True)["catalog_status"]["explicit_refresh"]
        failed = settled(cache)
        status = failed["catalog_status"]
        assert status["error"] == "old scan failure" and not status["refreshing"]
        assert status["explicit_refresh"]["id"] == accepted["id"]
        assert status["explicit_refresh"]["outcome"] == "failed"
        assert datetime.fromisoformat(status["explicit_refresh"]["completed_at"]).tzinfo
        assert failed["catalog_revision"] == initial["catalog_revision"]

        mode[0] = "partial"
        pending = cache.read(refresh=True, known_revision=failed["catalog_revision"])
        assert entered.wait(2)
        assert pending["unchanged"]
        status = pending["catalog_status"]
        assert status["refreshing"] and status["error"] is None
        receipt = status["explicit_refresh"]
        assert receipt == {"id": receipt["id"], "outcome": "running", "completed_at": None}
        assert receipt["id"] != accepted["id"]
        assert cache.read(refresh=True)["catalog_status"]["explicit_refresh"] == receipt
        elsewhere = settled(peer)
        assert elsewhere["catalog_revision"] != pending["catalog_revision"]
        assert "explicit_refresh" not in elsewhere["catalog_status"]

        release.set()
        partial = settled(cache)
        status = partial["catalog_status"]
        assert partial["catalog_revision"] != failed["catalog_revision"]
        assert status["checked_at"] is None and status["checked_recipe_count"] == 2
        assert status["error"] == catalog.EVIDENCE_UNAVAILABLE and not status["refreshing"]
        finished = status["explicit_refresh"]
        assert finished["id"] == receipt["id"] and finished["outcome"] == "partial"
        assert datetime.fromisoformat(finished["completed_at"]).tzinfo
        delta = cache.read(known_revision=partial["catalog_revision"])
        assert delta["unchanged"] and delta["catalog_status"]["explicit_refresh"] == finished
        assert [(row["id"], row["available"]) for row in partial["items"]] == [("one", True), ("two", False), ("three", True)]
    finally:
        release.set()
        cache.close()
        peer.close()


def test_new_partial_catalog_reports_its_own_evidence_and_storage_state(tmp_path, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation_control.display import DurableCatalogDisplay
    from tests.generation.test_generation_display import settled

    service, _ = setup_catalog(tmp_path, monkeypatch)
    unavailable = set()
    def evidence(_, recipe, identity):
        if recipe in unavailable:
            raise VersionReadUnavailable("fixture retained version temporarily unavailable")
        return {"identity_sha256": identity}

    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    reader = catalog.ClusterCatalogReader(service)
    read_display = reader.read_display
    stamp = "2025-01-12T12:00:00+00:00"
    clock = [0.]
    def reused(*, refresh):
        return {**read_display(refresh=refresh), "reused_worker_checked_at": stamp}

    monkeypatch.setattr(reader, "read_display", reused)
    cache = DurableCatalogDisplay(reader, lambda: catalog.catalog_context(service), tmp_path / "display",
                                 ttl_seconds=10, clock=lambda: clock[0])
    try:
        def full(*args, **kwargs):
            raise OSError("prior snapshot could not be saved")
        monkeypatch.setattr(cache._store, "write", full)
        assert settled(cache)["catalog_status"]["storage_error"] == "prior snapshot could not be saved"
        unavailable.add("two")
        cache.read(refresh=True)
        status = settled(cache)["catalog_status"]
        assert status["checked_at"] is None and status["error"] == catalog.EVIDENCE_UNAVAILABLE
        assert status["storage_error"] is None and status["cached"]
        unavailable.clear()
        clock[0] = 11
        recovered = settled(cache)["catalog_status"]
        assert recovered["state"] == "ready" and recovered["cached"] and recovered["checked_at"] == stamp
        assert recovered["storage_error"] == "prior snapshot could not be saved"
    finally:
        cache.close()


def test_catalog_rejects_changed_image_result(tmp_path, monkeypatch):
    service, _ = setup_catalog(tmp_path, monkeypatch, changed=True)
    with pytest.raises(AttemptFenced):
        catalog.ClusterCatalogReader(service).load(None, None)
    assert len(service.held_pins) == 1 and service.held_pins[0].closed


def test_display_uses_only_the_current_proofs_quantity_and_status(tmp_path, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.generation.acceptance import admission_evidence_fields

    service, _ = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    recipe = dict(id="one", dependencies_ready=True, validation_status="validated",
                  validation_accepted_episodes=40, validation_target_episodes=40, validation_note="older",
                  validation_quantity_shortfall=False, validation_evidence_verified=True)
    partial = dict(identity_sha256="current", accepted_episodes=2,
                   **admission_evidence_fields(2, shortfall_reason="smaller sample"))
    outcomes = iter([{}, None, partial])

    def evidence(*_):
        result = next(outcomes)
        if result is None:
            raise VersionReadUnavailable("temporary")
        return result

    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    for status in ("unverified", "temporarily_unavailable"):
        current = reader._with_evidence(recipe, "current", display=True)
        assert current["validation_status"] == status and not current["available"]
        assert not {"validation_note", "validation_quantity_shortfall", "validation_accepted_episodes",
                    "validation_target_episodes", "validation_evidence_verified"} & current.keys()
    recovered = reader._with_evidence(current, "current", display=True)
    assert recovered["validation_status"] == "validated_partial" and recovered["available"]
    assert (recovered["validation_accepted_episodes"], recovered["validation_target_episodes"]) == (2, 10)
    assert recovered["validation_quantity_shortfall"] and recovered["validation_note"] != "older"
    assert recipe["validation_accepted_episodes"] == 40


def test_display_catalog_keeps_other_recipes_when_one_evidence_read_is_unavailable(tmp_path, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    service, _ = setup_catalog(tmp_path, monkeypatch)
    reader = catalog.ClusterCatalogReader(service)
    unavailable = {"two"}
    def evidence(_, recipe, identity):
        if recipe in unavailable:
            raise VersionReadUnavailable("temporary fixed-version read")
        return {"identity_sha256": identity}
    monkeypatch.setattr("local_platform.generation.native_validation.service_evidence", evidence)
    try:
        with pytest.raises(VersionReadUnavailable):
            reader.load(None, None)
        items = {row["id"]: row for row in reader.read_display(refresh=False)["items"]}
        assert items["one"]["available"] and items["three"]["available"]
        assert not items["two"]["available"] and not items["two"]["validation_evidence"] and items["two"]["reason"]
        unavailable.clear()
        assert all(row["available"] for row in reader.read_display(refresh=True)["items"])
    finally:
        reader.close()


def test_cloud_display_does_not_start_workstation_scan(tmp_path, monkeypatch):
    from local_platform.generation_control.display import DisplayGenerationService, CatalogProcessLoader
    service, _ = setup_catalog(tmp_path, monkeypatch)
    def forbidden(*_args, **_kwargs):
        raise AssertionError('A cloud display cannot inspect workstation installations')
    monkeypatch.setattr(CatalogProcessLoader, 'load', forbidden)
    display = DisplayGenerationService(service.manager, forbidden)
    result = display.catalog()
    assert len(result['items']) == 3
    assert display._cloud_display
    display._strict_reads.close()
    display.display.close()


def native_catalog_rig(tmp_path, monkeypatch, *, source="maniskill_native", package="maniskill_execution",
                       class_name="ManiSkillExecutionService", routes=None, catalog=None):
    from importlib import import_module
    from local_platform.app import native_routing
    from local_platform.cluster_execution.service import ClusterService
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    from local_platform.cluster_pod.handlers import run_handler
    from local_platform.runs.manager import Manager
    from local_platform.protocol_plans import ProtocolPlanService

    service_class = getattr(import_module("local_platform." + package + ".service"), class_name)
    profile = SimpleNamespace(id="native", image="worker-one", sha256="profile-one")
    configuration = SimpleNamespace(routes=routes or {}, startup_seconds=300)
    cluster = ClusterService(SimpleNamespace(configuration=configuration))
    cluster.attach_model_adapters(model_qualifications=object(), external_models=object(), native_routing=native_routing)
    monkeypatch.setattr(cluster, "profile_for", lambda handler, *, route: catalog)
    manager = Manager(tmp_path / "data", cluster_execution=cluster)
    service = service_class(manager, ProtocolPlanService(manager.directory), project=tmp_path / "controller")
    monkeypatch.setattr(cluster, "native_profile", lambda *_: profile)
    worker = tmp_path / "worker"
    calls = []

    def models(instance):
        assert instance.project == worker
        return [{"id": "worker-policy", "status": "INSTALLED"}]

    def dispatch(runner, scope, identifier, handler, invocation, **kwargs):
        selected = kwargs["profile"]
        calls.append({"profile": selected.id, "image": selected.image, "timeout": kwargs["timeout"]})
        if rig.failure is not None:
            raise rig.failure
        context = SimpleNamespace(runtime_root=worker, check=lambda: None,
            envelope={"image_digest": selected.image, "profile_sha256": selected.sha256})
        from tests.cluster_execution.sealed_result import worker_result
        return worker_result(run_handler(handler, invocation, context))

    monkeypatch.setattr(service_class, "models", models)
    monkeypatch.setattr(RemoteWorkerRunner, "__init__", lambda *_: None)
    monkeypatch.setattr(RemoteWorkerRunner, "run", dispatch)
    rig = SimpleNamespace(service=service, manager=manager, profile=profile, calls=calls, failure=None)
    return rig


@pytest.mark.parametrize("source,package,class_name", [
    ("maniskill_native", "maniskill_execution", "ManiSkillExecutionService"),
    ("simpler_native", "simpler_execution", "SimplerExecutionService"),
])
def test_native_catalog_uses_worker_installation_and_refreshes_on_image_change(tmp_path, monkeypatch, source, package, class_name):
    rig = native_catalog_rig(tmp_path, monkeypatch, source=source, package=package, class_name=class_name)
    try:
        for _ in range(2):
            assert rig.service.options()["models"]["items"] == [{"id": "worker-policy", "status": "INSTALLED"}]
        rig.profile.image, rig.profile.sha256 = "worker-two", "profile-two"
        assert rig.service.options()["models"]["items"][0]["id"] == "worker-policy"
        # A display read waits for Pod startup plus a short scan, never the evaluation wall budget.
        assert rig.calls == [{"profile": "native", "image": image, "timeout": 360}
                             for image in ("worker-one", "worker-two")]
    finally:
        rig.manager.store.db.close()


def test_native_catalog_uses_its_declared_profile_of_the_execution_image(tmp_path, monkeypatch):
    from fastapi import HTTPException
    catalog = SimpleNamespace(id="catalog-cpu", image="worker-one", sha256="catalog-sha")
    rig = native_catalog_rig(tmp_path, monkeypatch, catalog=catalog,
                             routes={"native_catalog.maniskill_native": "catalog-cpu"})
    try:
        assert rig.service.options()["models"]["items"][0]["id"] == "worker-policy"
        assert [call["profile"] for call in rig.calls] == ["catalog-cpu"]
        catalog.image = "other-image"
        with pytest.raises(HTTPException, match="same immutable image") as error:
            rig.service.options()
        assert error.value.status_code == 503 and len(rig.calls) == 1
    finally:
        rig.manager.store.db.close()


def test_native_catalog_failure_is_cached_instead_of_starting_a_job_per_request(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from local_platform.cluster_execution.models import ClusterUnavailable
    from local_platform.cluster_execution import service as module
    clock = SimpleNamespace(monotonic=lambda: 120.0)
    monkeypatch.setattr(module, "time", clock)
    rig = native_catalog_rig(tmp_path, monkeypatch)
    rig.failure = ClusterUnavailable("Pod is still pending")
    try:
        for _ in range(3):
            with pytest.raises(HTTPException, match="Pod is still pending") as error:
                rig.service.options()
            assert error.value.status_code == 503
        assert len(rig.calls) == 1
        clock.monotonic = lambda: 180.0
        rig.failure = None
        assert rig.service.options()["models"]["items"][0]["id"] == "worker-policy"
        assert len(rig.calls) == 2
    finally:
        rig.manager.store.db.close()


def test_public_options_keep_plans_and_capacity_when_image_catalog_fails(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.cluster_execution.models import ClusterUnavailable
    from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
    from local_platform.evaluation_protocols import get_protocol
    from local_platform.maniskill_execution.api import mount_maniskill_execution_api
    rig = native_catalog_rig(tmp_path, monkeypatch)
    rig.failure = ClusterUnavailable("Pod is still pending")
    try:
        _, plans, wrapped = bind_evaluation_lifecycle(rig.manager, rig.service.plans, maniskill_execution=rig.service)
        protocol = get_protocol("maniskill-ppo-readme-example.v1")
        plan = plans.create({"name": "PPO", "selection": {"protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
        app = FastAPI()
        mount_maniskill_execution_api(app, wrapped["maniskill_execution"])
        with TestClient(app) as client:
            base = "/api/maniskill-executions"
            deferred = client.get(base + "/options?defer_models=true").json()
            assert deferred["models"]["deferred"] and not rig.calls
            combined = client.get(base + "/options").json()
            assert combined["plans"] == deferred["plans"] and combined["plans"]["items"][0]["id"] == plan["id"]
            assert combined["capacity"] and "Pod is still pending" in combined["models"]["error"]
            assert client.get(base + "/model-options").json() == combined["models"]
            assert len(rig.calls) == 1
    finally:
        rig.manager.store.db.close()


@pytest.mark.parametrize("suffix", ["", "-bundle"])
def test_source_coverage_checks_every_stream_before_gpu_admission(suffix):
    from local_platform.cluster_execution.artifact_store import robotwin_inputs
    from local_platform.cluster_execution.native_adapter import check_scene_inputs

    streams = [{"configuration_id": "click_bell:easy", "difficulty": "easy"},
               {"configuration_id": "click_alarmclock:hard", "difficulty": "hard"}]
    easy = SimpleNamespace(source_artifact={"layout": robotwin_inputs.LAYOUT + suffix})
    full = SimpleNamespace(source_artifact={"layout": robotwin_inputs.FULL_LAYOUT + suffix})
    check_scene_inputs("robotwin_serial_native", easy, streams[:1], {})
    with pytest.raises(ValueError, match="click_alarmclock:hard.*assets/background_texture"):
        check_scene_inputs("robotwin_serial_native", easy, streams, {})
    check_scene_inputs("robotwin_serial_native", full, streams, {})


def test_robodojo_binds_the_requested_component_to_the_selected_checkpoint():
    from local_platform.cluster_execution.native_adapter import check_scene_inputs, execution_profile
    from local_platform.cluster_execution.service import ClusterService

    source, model = "robodojo_native", "robodojo-pi05-seed2"
    mini = "assets-stack-bowls-seed0"
    profiles = {key: SimpleNamespace(policy={"topology": {"checkpoint_id": model, "adapter": "pi05-robodojo"}},
                source_artifact={"layout": "robodojo-native/" + key}) for key in (mini, "assets")}
    routes = {f"{source}.{model}": mini, f"{source}.{model}.assets": "assets"}
    cluster = ClusterService(SimpleNamespace(configuration=SimpleNamespace(routes=routes)))
    cluster.profile_for = lambda handler, *, route: profiles[routes[route]]
    service = SimpleNamespace(source=source)
    streams = [{"configuration_id": "stack_bowls", "eval_seed": 0},
               {"configuration_id": "align_blocks", "eval_seed": 2}]
    request = {"model_id": model}
    assert execution_profile(cluster, service, request) is profiles["assets"]
    check_scene_inputs(source, profiles["assets"], streams, request)
    with pytest.raises(ValueError, match="assets.inventory.json"):
        check_scene_inputs(source, profiles[mini], streams, request)
    request["asset_component"] = mini
    assert execution_profile(cluster, service, request) is profiles[mini]
    check_scene_inputs(source, profiles[mini], streams[:1], request)
    with pytest.raises(ValueError, match="align_blocks / seed 2"):
        check_scene_inputs(source, profiles[mini], streams, request)


def test_paired_simpler_catalog_selects_each_deployments_fixed_checkpoint():
    from local_platform.cluster_execution.native_adapter import execution_profile
    from local_platform.cluster_execution.service import ClusterService
    from local_platform.simpler_execution.service import SimplerExecutionService

    routes = {f"simpler_native.{variant}": variant for variant in ("octo-small", "octo-base")}
    routes["simpler_native"] = "octo-small"
    profiles = {variant: SimpleNamespace(id=variant, image="shared-policy",
                policy={"topology": {"adapter": "octo-simpler", "checkpoint_id": variant}})
                for variant in ("octo-small", "octo-base")}
    cluster = ClusterService(SimpleNamespace(configuration=SimpleNamespace(routes=routes)))
    cluster.profile_for = lambda handler, *, route: profiles[routes[route]]
    service = object.__new__(SimplerExecutionService)
    service.manager = SimpleNamespace(models=None)
    assert [row["id"] for row in cluster.native_models(service)] == ["octo-small", "octo-base"]
    for variant in profiles:
        assert execution_profile(cluster, service, {"model_id": variant}) is profiles[variant]
    routes["simpler_native.octo-base"] = "octo-small"
    from fastapi import HTTPException
    with pytest.raises(HTTPException, match="differs from its checkpoint"):
        cluster.native_models(service)
