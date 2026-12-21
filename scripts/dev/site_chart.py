"""Track a submitted Helm snapshot only after a matching confirmed site readback."""

from hashlib import sha256
import json
import re
import subprocess

if __package__:
    from . import plan_image_updates as updates, release_chart, release_inventory, site_delivery, site_qualifications
    from .plan_image_release import fingerprint
else:
    import plan_image_updates as updates
    import release_chart
    import release_inventory
    import site_delivery
    import site_qualifications
    from plan_image_release import fingerprint


def receipt(root, directory, current, observed, commit, digest):
    """Bind this site's accepted images and live result to the exact tree given to Helm."""
    if (not isinstance(observed, dict) or observed.get("revision") != current["revision"] or observed.get("auxiliaryHelm")
            or "appliedChart" in observed or "rollbackChartReview" in observed
            or not isinstance(observed.get("configMapUID"), str)
            or not observed["configMapUID"] or not isinstance(observed.get("readyPods"), dict)
            or not all(observed["readyPods"].get(k) for k in ("api", "web", "orchestrator"))
            or not isinstance(observed.get("imageBindingsDigest"), str)
            or not re.fullmatch("sha256:[a-f0-9]{64}", observed["imageBindingsDigest"])):
        raise ValueError("Expected a complete site readback for the submitted chart")
    if not isinstance(commit, str) or not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("Expected an exact chart source commit")
    try:
        if updates.revision(root, commit) != commit or release_chart.identity(root, commit, {}) != digest:
            raise ValueError("The submitted chart does not match the committed tree")
    except (ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError("The submitted chart source is unavailable or changed") from exc
    return {"schema": "sim-platform-applied-chart.v1", "source_commit": commit, "chart_sha256": digest,
            "site_sha256": site_delivery.site_key(directory), "release_sha256": fingerprint(current),
            "readback_sha256": fingerprint(observed)}


def _readback(root, directory, current):
    """Read the recovery pin and private Job identities from the same snapshot."""
    revision = current.get("revision") if isinstance(current, dict) else None
    if not isinstance(revision, str) or not release_inventory.REVISION.fullmatch(revision):
        raise ValueError("Expected a Helm revision for the chart readback")
    path = directory / ("observed-" + revision + ".json")
    try:
        path.lstat()
    except FileNotFoundError:
        return None, None
    if path != path.resolve() or not path.is_file():
        raise ValueError("Expected an ordinary site chart readback")
    raw = path.read_bytes()
    body = json.loads(raw, object_pairs_hook=site_delivery.unique)
    if not isinstance(body, dict):
        raise ValueError("Expected a site chart readback object")
    qualifications = site_qualifications.check(body, current)
    if qualifications and body.get("revision") != revision:
        raise ValueError("Site qualification readback belongs to a different revision")
    pin = {"observed_sha256": sha256(raw).hexdigest()}
    if "rollbackChartReview" in body:
        target = body["rollbackChartReview"]
        if ("appliedChart" in body or body.get("revision") != revision or not isinstance(target, str)
                or not release_inventory.REVISION.fullmatch(target) or int(target[1:]) >= int(revision[1:])):
            raise ValueError("Invalid chart review marker after rollback")
        pin["rollback_target"] = target
    elif "appliedChart" in body:
        proof = body.pop("appliedChart")
        if not isinstance(proof, dict) or proof != receipt(
            root, directory, current, body, proof.get("source_commit"), proof.get("chart_sha256")
        ):
            raise ValueError("The chart confirmation belongs to a different site, release or readback")
        pin.update(source_commit=proof["source_commit"], chart_sha256=proof["chart_sha256"])
    elif not qualifications:
        return None, None
    return pin, qualifications


def baseline(root, directory, current):
    """A standalone confirmation preserves Job evidence but identifies no chart."""
    pin, _ = _readback(root, directory, current)
    return pin if pin and ("source_commit" in pin or "rollback_target" in pin) else None


def accepted(root, directory, current):
    proof = baseline(root, directory, current)
    return proof if proof and "source_commit" in proof else None


def _check_pin(pin, expected):
    if (pin["observed_sha256"] if pin else None) != expected:
        raise ValueError("Rollback target chart observation changed")


def rollback_target(root, directory, target, expected, *, resuming=False):
    pin, _ = _readback(root, directory, target)
    if resuming or expected is not None:
        _check_pin(pin, expected)
    return pin


def restored(root, directory, current, observed, target, prior, *, executed):
    """Only our own successful rollback to a proven single release can rebind the chart."""
    pin, qualifications = _readback(root, directory, target)
    if pin != prior:
        raise ValueError("Rollback target chart changed during recovery")
    if not prior:
        return
    # Preserve the original Job identities, not a new qualification at the rollback revision.
    if qualifications:
        observed[site_qualifications.KEY] = qualifications
        site_qualifications.check(observed, current)
    if executed and "source_commit" in prior and not observed.get("auxiliaryHelm"):
        observed["appliedChart"] = receipt(
            root, directory, current, observed, prior["source_commit"], prior["chart_sha256"])
    else:
        observed["rollbackChartReview"] = target["revision"]


def verify_restored(root, directory, current, target, expected, *, withdrawal=False):
    """A committed withdrawal can only have carried forward a review marker."""
    prior, original = _readback(root, directory, dict(current, revision=target))
    _check_pin(prior, expected)
    saved, qualifications = _readback(root, directory, current)
    if qualifications != original:
        raise ValueError("Rollback qualification differs from the selected target")
    if not saved and not prior:
        return
    if not saved or not prior:
        raise ValueError("Missing rollback chart observation")
    if "rollback_target" in saved:
        if saved["rollback_target"] != target:
            raise ValueError("Rollback chart review names another target")
    elif (withdrawal or "source_commit" not in saved
          or any(saved[k] != prior.get(k) for k in ("source_commit", "chart_sha256"))):
        raise ValueError("Rollback chart confirmation differs from the selected target")


def deployment_paths(root, proof, target, paths):
    """Replace only the chart portion of the per-image union, retaining every other review."""
    if proof is None:
        return paths
    chart = release_chart.CHART
    if "rollback_target" in proof:
        return sorted(set(paths) | {chart})
    result = {p for p in paths if p != chart and not p.startswith(chart + "/")}
    diff = updates.git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
                       proof["source_commit"], target, "--", chart)
    result.update(name.decode() for name in diff.split(b"\0") if name)
    return sorted(result)
