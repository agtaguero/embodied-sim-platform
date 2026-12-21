"""Only an observed consumer of a planned role may move to its next formal pin."""

from copy import deepcopy

import pytest

from scripts.dev import image_promotion, release_inventory as inventory, release_site
from scripts.dev.site_image_values import derive


HELM = "0/lab/capture"
INIT = "0/lab/Deployment/import/initContainers/setup"
COMPOSE = "docker/demo/data"
PULL = "pull.invalid:5000"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64


def pin(role, digest=OLD):
    return release_site.pin(PULL, role, digest)


def observation(values, legacy=None, revision="r5"):
    return {"revision": revision, "legacyBindings": {} if legacy is None else legacy,
            "imageBindingsDigest": release_site.bindings_digest(revision, release_site.image_overlay(values))}


@pytest.fixture
def installed():
    # The same digest in different repositories must not cause a role-wide substitution.
    roles = ("control", "web", "bench-simpler", "policy-octo", "worker-data", "worker-resource")
    sources = {role: "old/" + role + "@" + OLD for role in roles}
    state = inventory.advance(None, {"revision": "r5", "images": sources}, "none", dict.fromkeys(roles, {}))
    site = {"formal": {"pull": PULL, "dockerPull": "local.invalid"}, "consumers": [["kubectl"]],
            "releaseHelm": [{"cluster": 0, "namespace": "lab", "release": "capture",
                             "helm": ["helm"], "chart": "/chart"}],
            "releaseWorkloads": [
                {"cluster": 0, "namespace": "lab", "kind": "Deployment", "name": "import",
                 "group": "initContainers", "container": "setup", "role": "worker-resource"},
                {"kind": "ComposeService", "name": "data", "role": "worker-data", "project": "demo", "service": "data",
                 "file": "/absent/compose.yml", "fileSha256": "7" * 64}]}
    main = {role: pin(role) for role in ("control", "web")}
    pair = {"id": "gpu", "image": pin("bench-simpler"),
            "topology": {"policy_image": pin("policy-octo"), "simulator_image": pin("bench-simpler"), "size": 2}}
    config = {"profiles": [pair], "input_staging_images": {"gpu": pin("worker-resource")}, "policies": [False, None, 1]}
    values = {"images": main, "clusterConfiguration": config, "replicas": {"api": 1, "web": 2},
              "releaseWorkloadImages": {INIT: pin("worker-resource"), COMPOSE: pin("worker-data")},
              "releaseHelmValues": {HELM: {"images": main, "clusterConfiguration": config}},
              "annotations": {"snapshot": main, "previous": pin("bench-simpler")}}
    values["releaseImageBindings"] = release_site.image_bindings(values)
    return site, state, values, release_site.records(state)


def test_updates_only_effective_consumers_with_no_aliases_or_io(installed, monkeypatch):
    site, state, values, images = installed
    images.update({"control": NEW, "bench-simpler": OTHER, "worker-resource": NEW, "worker-data": OTHER})
    observed = observation(values)
    original = deepcopy((installed, observed))

    def forbidden(*args, **kwargs):
        pytest.fail("Derivation must stay offline")

    with monkeypatch.context() as local:
        local.setattr(inventory, "read", forbidden)
        local.setattr("subprocess.run", forbidden)
        local.setattr("subprocess.Popen", forbidden)
        result = derive(site, state, values, observed, images)
    assert (installed, observed) == original
    assert result == derive(site, state, values, observed, images)
    expected = {"images/control": pin("control", NEW), "images/web": pin("web"),
                "staging/gpu": pin("worker-resource", NEW), "profile/gpu": pin("bench-simpler", OTHER),
                "profile/gpu/policy_image": pin("policy-octo"),
                "profile/gpu/simulator_image": pin("bench-simpler", OTHER)}
    assert release_site.image_bindings(result) == result["releaseImageBindings"] == expected
    auxiliary = result["releaseHelmValues"][HELM]
    assert release_site.image_bindings(auxiliary) == expected and auxiliary.keys() == {"images", "clusterConfiguration"}
    assert result["releaseWorkloadImages"] == {INIT: pin("worker-resource", NEW), COMPOSE: pin("worker-data", OTHER)}
    assert result["annotations"] == values["annotations"] and result["replicas"] == values["replicas"]
    assert result["clusterConfiguration"]["policies"] == [False, None, 1]
    assert result["clusterConfiguration"]["profiles"][0]["topology"]["size"] == 2
    plan = {"revision": "r6", "images": images}
    proposed = image_promotion.proposed(state, plan, "r5", dict.fromkeys(images, {}),
                                        lambda role, sha: {"role": role, "digest": sha, "podUID": role, "recipe": None})
    assert release_site.check_values(site, proposed, result) == {}
    result["replicas"]["api"] = 100
    assert (installed, observed) == original


def test_worker_only_update_uses_exact_current_slot_even_when_the_plan_reuses_an_older_digest():
    site = {"formal": {"pull": PULL}}
    catalog = {"worker-data": {}}
    first = inventory.advance(None, {"revision": "r5", "images": {"worker-data": "old/data@" + OLD}}, "none", catalog)
    values = {"images": {}, "releaseImageBindings": {}, "clusterConfiguration": {
        "profiles": [{"id": "data", "image": pin("worker-data"), "topology": "single"}]}}
    original = observation(values)
    next_values = derive(site, first, values, original, {"worker-data": NEW})
    assert next_values["releaseImageBindings"] == {"profile/data": pin("worker-data", NEW)}
    second = inventory.advance(first, {"revision": "r6", "images": {"worker-data": "new/data@" + NEW}}, "r5", catalog)
    previous = release_site.records(first)
    with pytest.raises(ValueError, match="revision"):
        derive(site, second, next_values, original, previous)
    with pytest.raises(ValueError, match="bindings"):
        derive(site, second, next_values, observation(values, revision="r6"), previous)
    restored = derive(site, second, next_values, observation(next_values, revision="r6"), previous)
    assert restored == {**values, "releaseImageBindings": {"profile/data": pin("worker-data")}}
    assert second["rollback"] == first["current"] and release_site.records(second) == {"worker-data": NEW}


def test_legacy_updates_selected_role_only_and_preserves_untouched_exceptions(installed):
    site, state, values, images = installed
    config = deepcopy(values["clusterConfiguration"])
    values["clusterConfiguration"] = config
    pair = config["profiles"][0]
    pair["image"] = "legacy.invalid/old/bench-simpler@" + OLD
    pair["topology"]["policy_image"] = "legacy.invalid/old/policy-octo@" + OLD
    values.pop("releaseImageBindings")
    legacy = image_promotion.legacy_bindings(site, state, values, "legacy.invalid")
    previous = deepcopy(values)
    images["bench-simpler"] = NEW
    result = derive(site, state, values, observation(values, legacy), images)
    moved = result["clusterConfiguration"]["profiles"][0]
    assert moved["image"] == moved["topology"]["simulator_image"] == pin("bench-simpler", NEW)
    assert moved["topology"]["policy_image"] == pair["topology"]["policy_image"]
    assert result["releaseImageBindings"] == release_site.image_bindings(result)
    assert values == previous
    assert {k for k in legacy if legacy[k]["legacy"] in result["releaseImageBindings"].values()} == {
        "profile/gpu/policy_image"}


@pytest.mark.parametrize("fault", [
    "none", "revision", "digest", "missing", "moved", "origin", "canonical", "ambiguous",
])
def test_requires_exact_observation_and_unique_legacy_source(installed, fault):
    site, state, values, images = installed
    values["clusterConfiguration"] = deepcopy(values["clusterConfiguration"])
    values["clusterConfiguration"]["profiles"][0]["image"] = "legacy.invalid/old/bench-simpler@" + OLD
    values["releaseImageBindings"] = release_site.image_bindings(values)
    legacy = image_promotion.legacy_bindings(site, state, values, "legacy.invalid")
    observed = observation(values, legacy)
    if fault == "none":
        observed = None
    elif fault == "revision":
        observed["revision"] = "r4"
    elif fault == "digest":
        observed["imageBindingsDigest"] = OLD
    elif fault == "missing":
        del observed["legacyBindings"]
    elif fault == "moved":
        legacy["profile/gpu/simulator_image"] = legacy.pop("profile/gpu")
    elif fault == "origin":
        state["current"]["images"]["bench-simpler"]["source"] = "other/bench-simpler@" + OLD
    elif fault == "canonical":
        legacy["profile/gpu"]["canonical"] = pin("policy-octo")
    else:
        state["current"]["images"]["web"]["source"] = "old/bench-simpler@" + OLD
    with pytest.raises(ValueError):
        derive(site, state, values, observed, {**images, "bench-simpler": NEW})


@pytest.mark.parametrize("fault", [
    "extra", "missing", "invalid", "stale", "empty-list", "other-site", "main-role", "aux-role",
    "helm-unbound", "workload-unbound", "workload-moved", "missing-role", "external", "collision", "phantom",
])
def test_rejects_incomplete_or_moved_bindings_even_before_an_unrelated_change(installed, fault):
    site, state, values, images = installed
    images["control"] = NEW
    if fault == "extra":
        images["new-role"] = NEW
    elif fault == "missing":
        del images["worker-data"]
    elif fault == "invalid":
        images["policy-octo"] = NEW.upper()
    elif fault == "stale":
        values["releaseImageBindings"]["profile/gpu"] = pin("bench-simpler", NEW)
    elif fault == "empty-list":
        values["releaseImageBindings"] = []
    elif fault == "other-site":
        site["formal"]["pull"] = "other.invalid"
    elif fault == "main-role":
        values["images"] = {"control": pin("web"), "web": pin("control")}
        values["releaseImageBindings"] = release_site.image_bindings(values)
    elif fault == "aux-role":
        values["releaseHelmValues"][HELM]["images"] = {"control": pin("web"), "web": pin("control")}
    elif fault == "helm-unbound":
        del values["releaseHelmValues"]
    elif fault == "workload-unbound":
        del values["releaseWorkloadImages"][INIT]
    elif fault == "workload-moved":
        site["releaseWorkloads"][0]["role"] = "worker-data"
    elif fault == "missing-role":
        site["releaseWorkloads"][0]["role"] = "unknown-role"
        del values["releaseWorkloadImages"][INIT]
    elif fault == "external":
        site["externalWorkloads"] = {"control": {"name": "old-api"}}
    elif fault == "phantom":
        values["images"] = {**values["images"], "worker-data": pin("worker-data")}
        values["releaseImageBindings"] = release_site.image_bindings(values)
    else:
        # The simulator field and a second profile cannot share one stable key.
        profiles = values["clusterConfiguration"]["profiles"]
        profiles.insert(0, {"id": "gpu/simulator_image", "image": pin("control")})
    before = deepcopy(installed)
    with pytest.raises(ValueError):
        derive(site, state, values, observation(values), images)
    assert installed == before


def test_keep_all_variants_until_a_separate_manual_consolidation(installed):
    site, state, values, images = installed
    key = "worker-data/warm"
    state["current"]["images"][key] = {"source": "old/warm@" + OTHER, "tag": "r5-warm"}
    config = values["clusterConfiguration"]
    config["profiles"].insert(0, {"id": "warm", "image": pin("worker-data", OTHER)})
    values["releaseImageBindings"] = release_site.image_bindings(values)
    images.update({"control": NEW, key: OTHER})
    observed = observation(values)
    result = derive(site, state, values, observed, images)
    assert result["clusterConfiguration"] == config
    assert result["releaseWorkloadImages"] == values["releaseWorkloadImages"]
    for attempted in (key, "worker-data"):
        with pytest.raises(ValueError, match="variants"):
            derive(site, state, values, observed, {**images, attempted: NEW})
    del images[key]
    with pytest.raises(ValueError, match="variant"):
        derive(site, state, values, observed, images)
    state["current"]["images"][key]["source"] = "old/warm@" + OLD
    config["profiles"][0]["image"] = pin("worker-data")
    values["releaseImageBindings"] = release_site.image_bindings(values)
    with pytest.raises(ValueError, match="Ambiguous"):
        derive(site, state, values, observation(values), {**images, key: OLD})


@pytest.mark.parametrize("key", ["helmValuesSha256", "deliveryValuesSha256"])
def test_derivation_rejects_drift_outside_the_image_overlay(installed, key):
    site, state, values, images = installed
    observed = observation(values)
    observed[key] = image_promotion.plan_image_release.fingerprint(values)
    images["web"] = NEW
    assert derive(site, state, values, observed, images)["images"]["web"] == pin("web", NEW)
    values["replicas"] = {"web": 5}
    with pytest.raises(ValueError, match="settings"):
        derive(site, state, values, observed, images)
