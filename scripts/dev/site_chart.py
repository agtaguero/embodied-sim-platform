"""Track a submitted Helm snapshot only after a matching confirmed site readback."""

from hashlib import sha256
import json
import re
import subprocess

if __package__:
    from . import plan_image_updates as updates, release_chart, release_inventory, site_delivery
    from .plan_image_release import fingerprint
else:
    import plan_image_updates as updates
    import release_chart
    import release_inventory
    import site_delivery
    from plan_image_release import fingerprint


def receipt(root, directory, current, observed, commit, digest):
    """Bind this site's accepted images and live result to the exact tree given to Helm."""
    if (not isinstance(observed, dict) or observed.get("revision") != current["revision"] or observed.get("auxiliaryHelm")
            or "appliedChart" in observed or not isinstance(observed.get("configMapUID"), str)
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


def accepted(root, directory, current):
    """Older sites have no chart proof. Never guess one from image source commits."""
    revision = current.get("revision") if isinstance(current, dict) else None
    if not isinstance(revision, str) or not release_inventory.REVISION.fullmatch(revision):
        raise ValueError("Expected a Helm revision for the chart readback")
    path = directory / ("observed-" + revision + ".json")
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    if path != path.resolve() or not path.is_file():
        raise ValueError("Expected an ordinary site chart readback")
    raw = path.read_bytes()
    body = json.loads(raw, object_pairs_hook=site_delivery.unique)
    if not isinstance(body, dict):
        raise ValueError("Expected a site chart readback object")
    if "appliedChart" not in body:
        return None
    proof = body.pop("appliedChart")
    if not isinstance(proof, dict) or proof != receipt(
        root, directory, current, body, proof.get("source_commit"), proof.get("chart_sha256")
    ):
        raise ValueError("The chart confirmation belongs to a different site, release or readback")
    return {"source_commit": proof["source_commit"], "chart_sha256": proof["chart_sha256"],
            "observed_sha256": sha256(raw).hexdigest()}


def deployment_paths(root, proof, target, paths):
    """Replace only the chart portion of the per-image union, retaining every other review."""
    if proof is None:
        return paths
    chart = release_chart.CHART
    result = {p for p in paths if p != chart and not p.startswith(chart + "/")}
    diff = updates.git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
                       proof["source_commit"], target, "--", chart)
    result.update(name.decode() for name in diff.split(b"\0") if name)
    return sorted(result)
