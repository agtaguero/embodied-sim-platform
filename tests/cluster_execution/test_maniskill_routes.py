"""Use real parsed profiles for both ManiSkill peers and the separate display-only worker."""
from dataclasses import replace
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.app import native_routing
from local_platform.cluster_execution import ClusterProfile
from local_platform.cluster_execution.service import ClusterService
from local_platform.evaluation_protocols import get_protocol
from local_platform.maniskill_execution.contract import PROFILE, VISUAL_PROTOCOL
from local_platform.maniskill_execution.service import ManiSkillExecutionService
from tests.cluster_execution import test_executor
from tests.cluster_execution.test_profile_v2 import cpu_profile, maniskill_profile_document


rig = test_executor.rig
SOURCE = "maniskill_native"
CATALOG = "native_catalog." + SOURCE
PPO = "maniskill-ppo.LiftPegUpright-v1.pd_joint_delta_pos"
PPO_ROUTE = SOURCE + "." + PPO
RGB_ROUTE = SOURCE + ".rgb-sac"


@pytest.fixture
def routes(rig, monkeypatch):
    from local_platform.cluster_execution import native_adapter

    def pair(adapter, checkpoint, name):
        doc = maniskill_profile_document(rig, adapter, checkpoint)
        doc.update(id=name, placement={"priorityClassName": "sim-batch"})
        return ClusterProfile.from_dict(doc)

    rgb = pair("maniskill-rgb-sac", "rgb-sac", "rgb")
    ppo = pair("maniskill-ppo", PPO, "ppo")
    ppo = replace(ppo, model_artifact={"ref": rgb.model_artifact["ref"][:-1] + "2", "sha256": "5" * 64})
    catalog = cpu_profile(rig.profile)
    catalog.update(id="display", handlers=["service.native_catalog"], placement={"priorityClassName": "sim-batch"},
                   model_artifact=rgb.model_artifact)
    display = ClusterProfile.from_dict(catalog)
    profiles = {p.id: p for p in (rgb, ppo, display)}
    mappings = {PPO_ROUTE: ppo.id, RGB_ROUTE: rgb.id, CATALOG: display.id}
    rig.executor.configuration = replace(rig.config, profiles=profiles, volumes=(), routes=mappings,
                                         artifact_backend="s3", callback_url="https://api/internal/v1")
    cluster = ClusterService(rig.executor)
    cluster.attach_model_adapters(model_qualifications=object(), external_models=object(), native_routing=native_routing)
    ppo_rows = get_protocol("maniskill-ppo-checkpoints.v1")["configurations"]
    lift, = [r for r in ppo_rows if r["checkpoint_id"] == PPO]
    other = next(r for r in ppo_rows if r["checkpoint_id"] != PPO)
    plans = {k: {"plan": {"protocol": {"id": "maniskill-ppo-checkpoints.v1"}, "configurations": v}}
             for k, v in {"lift": [lift], "other": [other], "many": [lift, other]}.items()}
    plans["visual"] = {"plan": {"protocol": {"id": VISUAL_PROTOCOL},
                                "configurations": get_protocol(VISUAL_PROTOCOL)["configurations"]}}
    service = object.__new__(ManiSkillExecutionService)
    service.plans = SimpleNamespace(get=lambda name, full: plans[name])
    service.manager = SimpleNamespace(models=None)
    calls = []
    items = [
        {"id": "rgb-sac", "execution_profile": service.profile, "status": "INSTALLED", "tasks": ["PickCube-v1"]},
        {"id": PPO, "execution_profile": PROFILE, "status": "NATIVE_VALIDATION_PENDING"},
        {"id": other["checkpoint_id"], "execution_profile": PROFILE, "status": "NATIVE_VALIDATION_PENDING"},
    ]

    def read(selected_cluster, selected_service, profile):
        assert selected_cluster is cluster and selected_service is service
        calls.append(profile.id)
        return list(items)

    monkeypatch.setattr(native_adapter, "read_native_models", read)
    return SimpleNamespace(cluster=cluster, service=service, mappings=mappings, profiles=profiles, calls=calls, items=items,
                           catalog=lambda: cluster.native_models(service),
                           choose=lambda plan, **extra: cluster.native_profile(service, {"plan_id": plan, **extra}))


def test_explicit_routes_share_one_cpu_catalog_without_an_execution_default(routes):
    assert routes.catalog() == routes.catalog() == routes.items[:2]
    assert routes.calls == ["display"]
    assert routes.choose("visual", model_id="rgb-sac") is routes.profiles["rgb"]
    assert routes.choose("lift") is routes.profiles["ppo"]
    for name in ("other", "many"):
        with pytest.raises(ValueError, match="ManiSkill"):
            routes.choose(name)
    # Route selection must be reapplied to a cached worker response.
    del routes.mappings[PPO_ROUTE]
    assert routes.catalog() == routes.items[:1]
    assert routes.calls == ["display"]


@pytest.mark.parametrize(("profile", "visible"), [("rgb", 0), ("ppo", 1)])
def test_paired_default_never_accepts_another_checkpoint_or_protocol(routes, profile, visible):
    routes.mappings.clear()
    routes.mappings.update({CATALOG: "display", SOURCE: profile})
    assert routes.catalog() == [routes.items[visible]]
    if profile == "rgb":
        assert routes.choose("visual", model_id="rgb-sac") is routes.profiles["rgb"]
    else:
        assert routes.choose("lift") is routes.profiles["ppo"]
    rejected = [("visual", {}), ("visual", {"model_id": PPO}), ("lift", {"model_id": "rgb-sac"}),
                ("many", {}), ("other", {}), ("lift", {}) if profile == "rgb" else ("visual", {"model_id": "rgb-sac"})]
    for plan, extra in rejected:
        with pytest.raises(ValueError, match="ManiSkill"):
            routes.choose(plan, **extra)


def test_explicit_and_paired_default_coexist(routes):
    routes.mappings[SOURCE] = routes.mappings.pop(PPO_ROUTE)
    assert routes.choose("lift") is routes.profiles["ppo"]
    assert routes.choose("visual", model_id="rgb-sac") is routes.profiles["rgb"]
    assert routes.catalog() == routes.items[:2]


def test_missing_route_cannot_use_an_implicit_single_handler_match(routes):
    del routes.mappings[RGB_ROUTE]
    del routes.profiles["rgb"]
    with pytest.raises(ValueError, match="ManiSkill"):
        routes.choose("other")
    assert routes.catalog() == routes.items[1:2]


def test_legacy_mounted_model_registry_must_match_the_execution_revision(routes):
    routes.profiles["legacy"] = replace(routes.profiles["display"], id="legacy",
                                        handlers=("service.native", "service.native_preflight"),
                                        model_artifact=routes.profiles["ppo"].model_artifact)
    routes.mappings.clear()
    routes.mappings.update({SOURCE: "legacy", CATALOG: "display"})
    with pytest.raises(HTTPException, match="model revisions"):
        routes.catalog()
    assert not routes.calls


def test_legacy_explicit_worker_still_handles_multi_checkpoint_plans(routes):
    default = replace(routes.profiles["display"], id="original",
                      handlers=("service.native", "service.native_preflight"))
    routes.profiles[default.id] = default
    routes.mappings[SOURCE] = default.id
    assert routes.choose("many") is default
    assert routes.choose("lift") is routes.profiles["ppo"]
    assert routes.catalog() == routes.items


@pytest.mark.parametrize("change", ["artifact", "missing", "checkpoint", "image", "handlers"])
def test_mismatched_display_configuration_is_rejected_before_submitting_a_job(routes, change):
    if change == "artifact":
        routes.profiles["display"] = replace(routes.profiles["display"], model_artifact=routes.profiles["ppo"].model_artifact)
    elif change == "missing":
        del routes.mappings[CATALOG]
    elif change == "checkpoint":
        routes.mappings[PPO_ROUTE] = "rgb"
    elif change == "image":
        routes.profiles["ppo"] = replace(routes.profiles["ppo"], image="test/other@sha256:" + "e" * 64)
    else:
        routes.profiles["rgb"] = replace(routes.profiles["rgb"], handlers=("service.native",))
    with pytest.raises(HTTPException) as failure:
        routes.catalog()
    assert failure.value.status_code == 503 and not routes.calls


@pytest.mark.parametrize("change", ["absent", "duplicate", "wrong-family", "wrong-task", "malformed"])
def test_catalog_cannot_fill_in_a_missing_or_ambiguous_checkpoint(routes, change):
    if change == "absent":
        routes.items.pop(0)
    elif change == "malformed":
        routes.items.append({"id": []})
    elif change == "wrong-family":
        routes.items[0]["execution_profile"] = PROFILE
    elif change == "wrong-task":
        routes.items[0]["tasks"] = ["PushCube-v1"]
    else:
        routes.items.append(routes.items[0])
    with pytest.raises(HTTPException, match="ManiSkill"):
        routes.catalog()
    assert routes.calls == ["display"]


def test_reject_gpu_catalog_or_different_explicit_policy_even_with_a_warm_cache(routes):
    assert routes.catalog() == routes.items[:2]
    pair = routes.profiles["ppo"]
    routes.profiles["display"] = replace(routes.profiles["display"], resources=pair.resources, gpu_class=pair.gpu_class)
    with pytest.raises(HTTPException, match="CPU"):
        routes.catalog()
    assert routes.calls == ["display"]
    routes.mappings[RGB_ROUTE] = "ppo"
    with pytest.raises(ValueError, match="ManiSkill"):
        routes.choose("visual", model_id="rgb-sac")


def test_preflight_uses_the_verified_plan_before_looking_up_a_remote_check(routes):
    from local_platform.cluster_execution.native_adapter import prepare_native

    record = routes.service.plans.get("other", full=True)
    routes.service.plans.get = lambda *args, **kwargs: pytest.fail("reopened an already frozen plan")
    with pytest.raises(ValueError, match="No ManiSkill execution route"):
        prepare_native(routes.cluster, routes.service, record, {"streams": []}, {"plan_id": "lift"}, deferred=True)
    assert not routes.calls
