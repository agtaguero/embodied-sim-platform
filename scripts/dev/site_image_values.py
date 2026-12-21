"""Derive the next Helm values from a verified site revision without consulting a live service."""

from collections import Counter
import json
import re

if __package__:
    from . import plan_image_updates as updates, release_helm, release_inventory as inventory
    from . import release_site, release_workloads
else:
    import plan_image_updates as updates
    import release_helm
    import release_inventory as inventory
    import release_site
    import release_workloads


def _helm_fields(selection):
    """Yield the writable locations corresponding to the chart's stable binding names."""
    for role in selection["images"]:
        yield "images/" + role, selection["images"], role
    config = selection["clusterConfiguration"]
    staging = config.get("input_staging_images", {})
    for name in staging:
        yield "staging/" + name, staging, name
    if not isinstance(config["profiles"], list):
        raise ValueError("Expected a list of worker profiles")
    for profile in config["profiles"]:
        prefix = "profile/" + profile["id"]
        yield prefix, profile, "image"
        topology = profile.get("topology")
        if isinstance(topology, dict):
            for field in topology:
                if field.endswith("_image"):
                    yield prefix + "/" + field, topology, field


def _consumers(site, state, values):
    # Historical readback only needs the then-enrolled targets. A new release
    # must explicitly bind every target currently registered at the site.
    workloads = release_workloads.selected(site, state, values)
    if len(workloads) != len(site.get("releaseWorkloads", ())):
        raise ValueError("Unbound auxiliary workload in site registration")
    for name in workloads:
        yield "workload/" + name, values["releaseWorkloadImages"], name
    selections = [("", values)]
    for name, selection in release_helm.selected(site, values).items():
        selections.append(("helm/" + name + "/", selection))
    for prefix, selection in selections:
        if selection["images"].keys() != state["current"]["images"].keys() & {"control", "web"}:
            raise ValueError("Expected the registered control and web images at " + prefix + "images")
        expected = release_site.image_bindings(selection)
        for name, owner, field in _helm_fields(selection):
            if name not in expected or expected.pop(name) != owner[field]:
                raise ValueError("Ambiguous Helm image binding: " + prefix + name)
            yield prefix + name, owner, field
        if expected:
            raise ValueError("Unsupported Helm image binding")


def _derive(site, state, values, observed, images):
    current = state["current"]
    if (state.keys() != {"current", "rollback"} or not inventory.REVISION.fullmatch(current["revision"])
            or not isinstance(observed, dict) or not isinstance(values.get("releaseImageBindings", {}), dict)):
        raise ValueError("Expected an accepted site revision, its observation and Helm values")
    release_site.settings_digest(values, release_site.observed_settings(observed))
    previous = release_site.records(state)
    if (not previous or images.keys() != previous.keys()
            or any(not isinstance(d, str) or not inventory.DIGEST.fullmatch(d) for d in images.values())):
        raise ValueError("The plan must include an immutable digest for every active role and variant")
    changed = {key for key, digest in images.items() if previous[key] != digest}
    variants = {key.partition("/")[0] for key in previous if "/" in key}
    if any(key.partition("/")[0] in variants for key in changed):
        raise ValueError("Consolidate active variants before automatic replacement")
    if changed.intersection(site.get("externalWorkloads", {})):
        raise ValueError("External workloads have no managed update target")

    affected = updates.profile_checks(state, values, changed, site, observed)
    legacy = observed["legacyBindings"]
    sources = Counter(row["source"] for row in current["images"].values())
    if any(sources[current["images"][row["key"]]["source"]] != 1 for row in legacy.values()):
        raise ValueError("Ambiguous original source for a legacy binding")
    authority = site["formal"]["pull"]
    by_pin = {release_site.pin(authority, key, digest): key for key, digest in previous.items()}
    if len(by_pin) != len(previous):
        raise ValueError("Ambiguous role variants have the same formal image")

    # JSON decoding makes every consumer independent, including when a caller
    # used one nested dict for two configurations or an unrelated snapshot.
    result = json.loads(json.dumps(values, allow_nan=False))
    if result != values:
        raise ValueError("Expected JSON Helm values")
    replaced = {}
    for position, owner, field in _consumers(site, state, result):
        old_pin = legacy[position]["canonical"] if position in legacy else owner[field]
        key = by_pin[old_pin]
        if key in changed:
            replaced[position] = key
            owner[field] = release_site.pin(authority, key, images[key])
    if sorted(replaced) != affected or set(replaced.values()) != changed:
        raise ValueError("Planned roles and selected image consumers differ")
    result["releaseImageBindings"] = release_site.image_bindings(result)

    # check_values only consumes source digests. This projection is not an
    # accepted inventory and must never be used for promotion or rollback.
    projected = {"current": {"images": {key: {"source": key + "@" + digest} for key, digest in images.items()}}}
    remaining = {k: row for k, row in legacy.items() if k not in replaced}
    if release_site.check_values(site, projected, result, legacy) != remaining:
        raise ValueError("Unexpected change to legacy image consumers")
    return result


def derive(site, state, values, observed, images):
    """Update only enrolled image consumers in a copy of the complete previous values.

    The caller verifies the catalog, accepted ledger, site identity, full
    values and observation files, and the role-to-digest build plan.
    """
    try:
        return _derive(site, state, values, observed, images)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Incomplete site, release or Helm binding data") from exc


def model_targets(previous, updated):
    """Return changed object-backed workers eligible for release qualification."""
    before, after = previous["clusterConfiguration"], updated["clusterConfiguration"]
    if after.get("artifact_backend") != "s3":
        return set()
    old = {p["id"]: p for p in before["profiles"]}
    # derive() has already restricted every profile change to its own image or a topology peer.
    return {
        p["id"] for p in after["profiles"]
        if p != old[p["id"]] and p.get("model_artifact") and p["model_artifact"] == old[p["id"]].get("model_artifact")
        and "service.model_qualification" in p.get("handlers", [])
    }


def renew_models(previous, updated, replacements):
    """Amend only the selected attempts for changed model workers on the primary release."""
    changed = model_targets(previous, updated)
    after = updated["clusterConfiguration"]
    selected = after.setdefault("release_model_qualifications", {})
    if (after.get("artifact_backend") != "s3" or not isinstance(selected, dict)
            or not isinstance(replacements, dict) or not replacements):
        raise ValueError("Provide sealed model receipts for the changed object-backed profiles")
    attempts = {item["attempt_id"] for item in selected.values()}
    for model, row in replacements.items():
        if (not re.fullmatch("[0-9a-f]{16}", model) or not isinstance(row, dict)
                or set(row) != {"profile_id", "attempt_id", "qualification_sha256"}
                or not isinstance(row["profile_id"], str) or row["profile_id"] not in changed
                or not isinstance(row["attempt_id"], str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", row["attempt_id"])
                or row["attempt_id"] in attempts or not isinstance(row["qualification_sha256"], str)
                or not re.fullmatch("[0-9a-f]{64}", row["qualification_sha256"])
                or model in selected and selected[model]["profile_id"] != row["profile_id"]):
            raise ValueError("Expected a fresh sealed attempt for the same changed model profile")
        attempts.add(row["attempt_id"])
    if any(item["profile_id"] in changed and model not in replacements for model, item in selected.items()):
        raise ValueError("Missing receipt for a previously selected model on a changed profile")
    selected.update(replacements)
