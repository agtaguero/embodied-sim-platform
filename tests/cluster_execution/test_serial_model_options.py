"""HTTP choice of fixed-family models must be independent of the API machine's runtime."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.app import native_routing
from local_platform.cluster_execution.service import ClusterService
from local_platform.evaluation.lifecycle import ExecutionFacade
from local_platform.execution_errors import AttemptFenced, VersionReadUnavailable
from local_platform.models.cluster_qualification import ClusterModelQualifications, HANDLER
from local_platform.models.control import ModelControl
from local_platform.runs.repository import Store
from local_platform.robocasa_execution import model_registry as casa
from local_platform.robocasa_serial.api import mount_robocasa_serial_api
from local_platform.robocasa_serial.service import RoboCasaSerialService
from local_platform.robotwin_execution import model_registry as twin
from local_platform.robotwin_serial.api import mount_robotwin_serial_api
from local_platform.robotwin_serial.service import RoboTwinSerialService


def forbidden(*_):
    raise AssertionError("Unexpected API runtime or unrelated model lookup")


@pytest.fixture(params=["robotwin", "robocasa"])
def station(request, tmp_path, monkeypatch):
    kind = request.param
    module, service_type, registry_type, mount = {
        "robocasa": (casa, RoboCasaSerialService, casa.RoboCasaModelRegistry, mount_robocasa_serial_api),
        "robotwin": (twin, RoboTwinSerialService, twin.RoboTwinModelRegistry, mount_robotwin_serial_api),
    }[kind]
    profile = SimpleNamespace(id="accepted", sha256="a" * 64, image="worker@sha256:" + "b" * 64,
                              handlers=[HANDLER, "service.native"], qualification={kind: {}})
    config = SimpleNamespace(routes={}, profiles={profile.id: profile}, evaluation_warmup_seconds={})
    executor = SimpleNamespace(store=SimpleNamespace(directory=tmp_path), configuration=config,
                               resolve_profile=lambda *_: profile)
    cluster = SimpleNamespace(executor=executor, native_routing=native_routing, native_profile=lambda *_: profile)
    cluster.native_warmup_capability = lambda *args: ClusterService.native_warmup_capability(cluster, *args)
    cluster.model_qualifications = ClusterModelQualifications(cluster)
    lock = SimpleNamespace(cluster_execution=cluster, snapshot=lambda: {})
    models = ModelControl(tmp_path, None, lock)
    manager = SimpleNamespace(directory=tmp_path, models=models, compute_lock=lock, cluster_execution=cluster)
    registry = registry_type(manager)
    models.attach_native_registry(registry)
    manager.store = Store(tmp_path)
    plans = SimpleNamespace(list=lambda **_: {"items": []})
    service = service_type(manager, plans, registry, project=tmp_path)
    app = FastAPI()
    mount(app, ExecutionFacade(SimpleNamespace(manager=manager), service, kind + "_serial_execution"))
    prefix = f"/api/{kind}-serial-executions/"
    monkeypatch.setattr(registry, "_config", forbidden)

    def add(index, status="READY", **changes):
        model = dict(id=f"{index:016x}", name=f"registration {index}", model_kind="vision_language_action",
                     algorithm=module.ALGORITHM, execution_profile=module.PROFILE, status=status, benchmark_id=kind,
                     model_ready=status == "READY", cluster_profile_id=profile.id, cluster_profile_sha256=profile.sha256,
                     cluster_model_kind=kind, cluster_image_digest=profile.image, cluster_qualification_sha256="c" * 64)
        return models._save("models", {**model, **changes})

    try:
        with TestClient(app) as client:
            def get(suffix="model-options"):
                answer = client.get(prefix + suffix)
                assert answer.status_code == 200, answer.text
                return answer.json()
            yield SimpleNamespace(get=get, add=add, models=models, kind=kind, profile=profile, config=config,
                                  registry=registry, manager=manager, module=module, facade=cluster.model_qualifications)
    finally:
        models.db.close()
        manager.store.db.close()


def test_empty_catalog_can_reach_the_same_target_as_qualification(station):
    deferred = station.get("options?defer_models=true")
    assert deferred["models"] == {"deferred": True, "items": []}
    row, = station.get()["items"]
    assert row["id"] is None and row["status"] == "BLOCKED" and not row["model_ready"]
    assert row["error"] and row["execution_profile"] == station.module.PROFILE
    assert station.get("options")["models"]["items"] == [row]
    pending = station.registry.submit()
    same, = station.get()["items"]
    assert same["id"] == pending["id"] and same["status"] == "VALIDATING"
    assert same["execution_profile"] == row["execution_profile"]


def test_missing_qualification_route_explains_the_cluster_gap(station):
    station.profile.qualification.clear()
    row, = station.get()["items"]
    assert not row["model_ready"] and row["status"] == "NOT_INSTALLED" and "集群" in row["error"]


@pytest.mark.parametrize("seconds", [None, 90])
def test_failed_rollout_cannot_hide_the_last_qualified_profile(station, monkeypatch, seconds):
    accepted = station.add(1)
    for n in range(2, 204):
        station.add(n, execution_profile="unrelated")
    latest = station.add(204, "REJECTED", error="candidate failed", cluster_profile_id="candidate")
    monkeypatch.setattr(station.models, "list", forbidden)
    checked = []

    def verify(identifier, profile):
        checked.append((identifier, profile.id))
        return {"verified": True}

    monkeypatch.setattr(station.facade, "binding", verify)
    if seconds:
        station.config.evaluation_warmup_seconds[station.profile.id] = seconds
    failed, usable = station.get()["items"]
    assert failed["id"] == latest["id"] and failed["status"] == "REJECTED"
    assert usable["id"] == accepted["id"] and usable["status"] == "READY"
    assert usable.get("warmup_idle_seconds") == seconds
    assert checked == [(accepted["id"], station.profile.id)]
    warm = station.get("model-options?warmup_model=" + accepted["id"])
    assert warm["supported"] == bool(seconds)
    if seconds:
        assert warm["idle_seconds"] == seconds


def test_selected_release_can_restore_an_older_registration_for_a_replaced_profile(station, monkeypatch):
    earlier = station.add(1)
    selected = station.add(2, cluster_profile_id="retired")
    blocked = station.add(3)
    profile = station.profile
    station.config.release_model_qualifications = {selected["id"]: {"profile_id": profile.id}}
    verified = []

    def check(model):
        verified.append(model["id"])
        if model["id"] == selected["id"]:
            return dict(model, cluster_profile_id=profile.id)
        return model

    def invalid(identifier, target):
        assert identifier == blocked["id"] and target is profile
        raise AttemptFenced("invalid proof")

    monkeypatch.setattr(station.facade, "project_registered", check)
    monkeypatch.setattr(station.facade, "binding", invalid)
    stale, usable = station.get()["items"]
    assert stale["id"] == blocked["id"] and stale["status"] == "BLOCKED"
    assert usable["id"] == selected["id"] and usable["status"] == "READY"
    assert usable["cluster_profile_id"] == profile.id
    assert verified == [blocked["id"], selected["id"]] and earlier["id"] not in verified


@pytest.mark.parametrize("error", [AttemptFenced, VersionReadUnavailable])
def test_proof_failure_never_reuses_a_ready_row(station, monkeypatch, error):
    accepted = station.add(1)

    def fail(*args):
        raise error("unavailable")

    monkeypatch.setattr(station.facade, "binding", fail)
    row, = station.get()["items"]
    assert row["id"] == accepted["id"] and row["status"] == "BLOCKED" and not row["model_ready"]
    assert station.models._get("models", accepted["id"]) == accepted


def test_local_picker_still_uses_the_registered_local_catalog(station, monkeypatch):
    station.manager.cluster_execution = station.manager.compute_lock.cluster_execution = None
    local = dict(id=None, status="NOT_INSTALLED", error="local binding")
    monkeypatch.setattr(station.registry, "catalog", lambda: local)
    assert station.get() == {"items": [local]}
