"""One explicit re-reservation after a failed first CPU publication. Called under the publisher locks."""

from copy import deepcopy
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re

if __package__:
    from . import cpu_pilot_qualification as cpu, image_promotion as flow, main_release, seed_recovery as recovery
else:
    import cpu_pilot_qualification as cpu
    import image_promotion as flow
    import main_release
    import seed_recovery as recovery


evidence = cpu.evidence
site_api = cpu.release_site
fingerprint = cpu.release.fingerprint
SCHEMA = "sim-platform-cpu-pilot-failure.v1"


def _original(text, checksum):
    if sha256(text.encode()).hexdigest() != checksum:
        raise ValueError("The original CPU recovery evidence changed")
    return json.loads(text, object_pairs_hook=evidence.single._unique)


def _empty_site(directory):
    if (any(os.path.lexists(directory / name) for name in (
        "releases.json", "last-promoted.json", "legacy-bindings.json", flow.site_delivery.MARKER,
        flow.site_promotion.PREPARED,
    )) or any(p.name.startswith(("observed-r", "bindings-r", "workloads-r", "helm-r")) for p in directory.iterdir())):
        raise ValueError("Cannot replan a CPU pilot with an existing release history")


def resume(archive, pending, command, promoting):
    """Bind the open r4 journal to the immutable failure receipt across prepare and confirmation."""
    if not pending or cpu.RECOVERY not in pending:
        raise ValueError("Reconcile the existing CPU failure receipt with its pending release")
    if command == "reserve" or promoting and pending.get("qualificationOnly") is True:
        raise ValueError("Run prepare separately before promoting the restored CPU pilot")
    record = evidence._read(archive, pending[cpu.RECOVERY])
    if record["schema"] != SCHEMA or record["reservation"]["current"]["revision"] != "r4":
        raise ValueError("Unexpected CPU recovery receipt")
    journal = dict(record["reservation"], **{cpu.RECOVERY: pending[cpu.RECOVERY]})
    overlay = _original(record["overlay_json"], record["overlay_sha256"])
    if pending.get("qualificationOnly") is True:
        journal["qualificationOnly"] = True
    else:
        journal["preparedBindingsDigest"] = site_api.bindings_digest("r4", overlay)
    evidence._same(pending, journal, "replanned CPU journal")
    path = archive.with_name("pending.json")
    prepared = archive.with_name("prepared-image-values.json")
    evidence._read(prepared, record["overlay_sha256"])
    return record, {path: cpu._raw_digest(path, pending), prepared: record["overlay_sha256"],
                    archive: pending[cpu.RECOVERY]}


def _head(site):
    helm = [*site["helm"], "-n", site["namespace"]]
    status = flow.command_json([*helm, "status", site["release"], "-o", "json"])
    flow._check_seed(site, "r4", status)
    history = flow.command_json([*helm, "history", site["release"], "-o", "json"])
    recovery._history(site, 2, history, status)
    return history, status


def _admission(spec, container):
    """Remove only node placement and the stock service account projection from a live Pod."""
    if not spec.pop("nodeName"):
        raise ValueError
    for key, default in (("priority", 0), ("preemptionPolicy", "PreemptLowerPriority"),
                         ("enableServiceLinks", True)):
        evidence._same(spec.pop(key, default), default, "default Pod placement")
    for rule in spec.pop("tolerations", []):
        if (rule.get("key") not in {"node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable"}
                or rule != dict(key=rule["key"], operator="Exists", effect="NoExecute", tolerationSeconds=300)):
            raise ValueError
    if spec.get("automountServiceAccountToken") is True:
        volume = spec["volumes"].pop()
        name = volume["name"]
        if not re.fullmatch(r"kube-api-access-[a-z0-9]+", name):
            raise ValueError
        expected = dict(name=name, projected=dict(defaultMode=420, sources=[
            {"serviceAccountToken": {"expirationSeconds": 3607, "path": "token"}},
            {"configMap": {"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}},
            {"downwardAPI": {"items": [{"path": "namespace", "fieldRef": {
                "apiVersion": "v1", "fieldPath": "metadata.namespace"}}]}},
        ]))
        evidence._same(volume, expected, "service account projection")
        evidence._same(container["volumeMounts"].pop(), dict(
            name=name, mountPath="/var/run/secrets/kubernetes.io/serviceaccount", readOnly=True), "token mount")


def _template(template, *, pod=False):
    """Compare the entire chart Pod spec, accounting for API defaults on these three Deployments."""
    spec = deepcopy(template["spec"])
    container, = spec["containers"]
    if pod:
        _admission(spec, container)
    spec.setdefault("restartPolicy", "Always")
    spec.setdefault("dnsPolicy", "ClusterFirst")
    spec.setdefault("schedulerName", "default-scheduler")
    spec.setdefault("serviceAccount", spec["serviceAccountName"])
    container.setdefault("terminationMessagePath", "/dev/termination-log")
    container.setdefault("terminationMessagePolicy", "File")
    for port in container.get("ports", []):
        port.setdefault("protocol", "TCP")
    for env in container.get("env", []):
        env.get("valueFrom", {}).get("fieldRef", {}).setdefault("apiVersion", "v1")
    for name in ("readinessProbe", "livenessProbe", "startupProbe"):
        if name in container:
            probe = container[name]
            probe["httpGet"].setdefault("scheme", "HTTP")
            probe.setdefault("timeoutSeconds", 1)
            probe.setdefault("successThreshold", 1)
            probe.setdefault("failureThreshold", 3)
    for budget in container.get("resources", {}).values():
        if type(budget.get("cpu")) is int:
            budget["cpu"] = str(budget["cpu"])
    for volume in spec["volumes"]:
        if "configMap" in volume:
            volume["configMap"].setdefault("defaultMode", 420)
    return spec, template["metadata"]["annotations"]


def _workload(trial, expected, deployment, pods, sets):
    """Prove that one ready Pod descends through the exact restored Deployment and ReplicaSet."""
    for listing in (pods, sets):
        if any(listing.get("metadata", {}).get(k) for k in ("continue", "remainingItemCount")):
            raise ValueError
    pod, = pods["items"]
    replica, = (row for row in sets["items"] if row["spec"]["replicas"])
    spec = deployment["spec"]
    template = expected["template"]
    container, = template["spec"]["containers"]
    name = container["name"]
    counts = (expected["replicas"], spec["replicas"], replica["spec"]["replicas"],
              deployment["status"]["readyReplicas"], deployment["status"]["updatedReplicas"])
    if (any(type(n) is not int or n != 1 for n in counts) or spec.get("paused")
            or deployment["metadata"]["name"] != trial.site["release"] + "-" + name
            or pod["status"]["phase"] != "Running" or pod["status"].get("initContainerStatuses")
            or pod["status"].get("ephemeralContainerStatuses")):
        raise ValueError
    labels = template["metadata"]["labels"]
    evidence._same(spec["selector"], expected["selector"], "CPU selector")
    evidence._same(spec["selector"], dict(matchLabels=labels), "CPU labels")
    evidence._same(spec["template"]["metadata"]["labels"], labels, "CPU template labels")
    for obj in (deployment, replica, pod):
        meta = obj["metadata"]
        if meta["namespace"] != trial.site["namespace"] or not meta["uid"] or meta.get("deletionTimestamp"):
            raise ValueError
    for obj, parent, kind in ((pod, replica, "ReplicaSet"), (replica, deployment, "Deployment")):
        owner, = obj["metadata"]["ownerReferences"]
        if (owner["controller"] is not True or owner["kind"] != kind
                or any(owner[k] != parent["metadata"][k] for k in ("uid", "name"))):
            raise ValueError
    instance = replica["spec"]["template"]
    generated = {**labels, "pod-template-hash": instance["metadata"]["labels"]["pod-template-hash"]}
    for obj in (instance, pod):
        evidence._same(obj["metadata"]["labels"], generated, "restored Pod labels")
    for actual in (spec["template"], instance, pod):
        evidence._same(_template(actual, pod=actual is pod), _template(template), "restored Pod template")
    status, = pod["status"]["containerStatuses"]
    if status["name"] != name or status["ready"] is not True or status["state"].keys() != {"running"}:
        raise ValueError
    cpu.checks._image_id(status["imageID"], container["image"], trial.configs["web" if name == "web" else "control"])


def _live(trial, pending, prepared, formal, candidate, reservation, *, vacant):
    """Read Helm, Kubernetes and the two registries. Never execute in a Pod or publish a tag."""
    site = trial.site
    with recovery._checking("the CPU rollback history"):
        history, status = _head(site)
        snapshots = {f"r{n}": cpu.snapshot(site, n) for n in (1, 2, 3)}
        result = recovery.diagnose(site, pending, prepared, history, status, snapshots)
        if not result["seed_pin_verified"] or result["failed_revision"] != "r2":
            raise ValueError
        seed = recovery.seed_fingerprint(site, dict(trial.plan, revision="r4"), status, *snapshots["r3"])
    with recovery._checking("the original CPU candidates and qualification Jobs"):
        if trial.verify(cpu.observe(trial, candidate)) != pending[cpu.GROUP]:
            raise ValueError
    with recovery._checking("the restored CPU Deployments, Pods and ConfigMaps"):
        kubectl = [*site["kubectl"], "-n", site["namespace"]]
        pods, observed = site_api._chart_workloads(
            site, 3, snapshots["r3"][1], kubectl, candidate, trial.plan["images"],
            candidate_check=partial(_workload, trial))
        if observed["manifest"] != snapshots["r3"][2] or len({uid for uid, in pods.values()}) != 3:
            raise ValueError
    if flow._existing_release_tags(formal, pending["current"]["images"]) != trial.plan["images"].keys():
        raise ValueError("Missing original CPU release tags for r2")
    if vacant and flow._existing_release_tags(formal, reservation["current"]["images"]):
        raise ValueError("The CPU pilot r4 tags are already occupied")
    with recovery._checking("the current CPU recovery revision"):
        evidence._same(_head(site), (history, status), "Helm recovery head")
        return seed, dict(history_sha256=fingerprint(history), status_sha256=fingerprint(status), readyPods=pods,
                          revisions={rev: recovery._seed_digest(site, int(rev[1:]), *data)
                                     for rev, data in snapshots.items()})


def recheck(trial, record, formal, candidate, *, vacant):
    pending = _original(record["pending_json"], record["pending_sha256"])
    prepared = _original(record["overlay_json"], record["overlay_sha256"])
    seed, facts = _live(trial, pending, prepared, formal, candidate, record["reservation"], vacant=vacant)
    evidence._same((seed, facts), (record["reservation"][cpu.SEED], record["observed"]), "restored CPU seed")
    _empty_site(Path(trial.site["stateDirectory"]))
    trial.guard()


def reserve(trial, plan, proposed, values, formal, candidate):
    if not trial or plan["revision"] != "r4" or trial.args.command != "reserve":
        raise ValueError("Only a failed initial CPU upgrade from r1 to r2 can be replanned as r4")
    args, site = trial.args, trial.site
    if any(site.get(k) for k in ("releaseHelm", "releaseWorkloads", "externalWorkloads")):
        raise ValueError("Replan only an initial CPU site without additional consumers")
    directory = Path(site["stateDirectory"])
    path, overlay, archive = (directory / name for name in ("pending.json", "prepared-image-values.json", cpu.ARCHIVE))
    _empty_site(directory)
    for source, value in ((args.plan, plan), (args.values, values), (args.site, site)):
        trial.remember(source, value)
    (pending_pin, overlay_pin), = args.after_failed_cpu_pilot
    current = evidence.single._read(path)
    current_pin = sha256(current).hexdigest()
    trial.files.update({path: current_pin, overlay: overlay_pin})
    # After a lost response, the original journal is available only in the pinned archive.
    retry = current_pin != pending_pin
    if retry:
        active = evidence._read(path, current_pin)
        if cpu.RECOVERY not in active or active.get("qualificationOnly") is not True:
            raise ValueError("Expected the reviewed CPU pending journal or its unprepared r4 reservation")
        original = evidence._read(archive, active[cpu.RECOVERY])["pending_json"]
    else:
        original = current.decode()
    pending = _original(original, pending_pin)
    raw_overlay = evidence.single._read(overlay).decode()
    prepared = _original(raw_overlay, overlay_pin)
    evidence._same(prepared, site_api.image_overlay(values), "original CPU overlay")
    submitted = dict(values, **prepared)
    if any(key in values and values[key] != value for key, value in prepared.items()):
        raise ValueError("Conflicting CPU image bindings")
    site_api.check_values(site, proposed, submitted)
    trial.fields.update(cpu.settings(site, plan, submitted))
    # Reconstruct every field of the r2 journal from the verified r4 proposal, including its source and tags.
    old = deepcopy(proposed)
    old["current"]["revision"] = "r2"
    for row in old["current"]["images"].values():
        row["tag"] = "r2"
    old.update(trial.fields)
    old[cpu.INPUTS] = cpu._inputs(args, dict(plan, revision="r2"))
    old[cpu.SEED] = pending.get(cpu.SEED)
    old["preparedBindingsDigest"] = site_api.bindings_digest("r2", prepared)
    evidence._same(pending, old, "prepared CPU r2 journal")
    trial.guard()
    seed, facts = _live(trial, pending, prepared, formal, candidate, proposed, vacant=True)
    reservation = dict(proposed, **trial.fields, **{cpu.SEED: seed})
    record = dict(schema=SCHEMA, pending_json=original, pending_sha256=pending_pin, overlay_json=raw_overlay,
                  overlay_sha256=overlay_pin, reservation=reservation, observed=facts)
    # The receipt always reaches durable storage first. A matching orphan can be reused after interruption.
    trial.guard()
    token = main_release._install(archive, record)
    trial.files[archive] = token
    journal = dict(reservation, qualificationOnly=True, **{cpu.RECOVERY: token})
    recheck(trial, record, formal, candidate, vacant=True)
    if retry:
        evidence._same(active, journal, "existing CPU r4 reservation")
    else:
        flow.inventory.write(path, journal)
        main_release.build_batch_progress._sync(directory)
    print(json.dumps(dict(revision="r4", qualificationOnly=True, recovery_sha256=token, next="prepare",
                          published=False, deployed=False, confirmed=False)))
