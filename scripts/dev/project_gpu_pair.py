"""Check an exclusive projection or a frozen shared S3 Job. Never submit or grant a GPU.

For paired-time-slicing, supply the shared profile and its exact reserve. Use
shared_profile_sha256 in the witness. The Job retains its original placement
and device requests. For a calibrated pool pin its original sizing report
with --calibration. A combined VRAM shortfall returns 1 with the measured
margin. Exclusive projections retain their diagnostic-only meaning.
"""

import argparse
from copy import deepcopy
import json

from local_platform.cluster_execution.artifact_store.repository import artifact_ref, parse_ref
from local_platform.cluster_execution.artifact_store.storage import file_plan, version_identity
from local_platform.cluster_execution.artifacts import digest
from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.gpu_placement import gpu_node_digest
from local_platform.cluster_execution.models import AttemptFenced, dns_label, document_digest, validate_envelope
from local_platform.cluster_execution.protocol import AttemptProtocol
from scripts.dev import audit_gpu_pair, check_gpu_pair, plan_gpu_probe
from scripts.dev.build_staged_image import pinned
from scripts.dev.gpu_pair_records import OfflineRenderer, projected_devices


class SavedRevisions:
    """Read the pinned ArtifactStore.resolve documents without contacting the object service."""

    def __init__(self, pins):
        self.records = {}
        self.used = set()
        for path, checksum in pins:
            doc = pinned(path, checksum)
            project, number = doc["project_id"], doc["revision"]
            ref = artifact_ref(project, doc["artifact_id"], number)
            parse_ref(ref, "default")
            if (type(number) is not int or ref in self.records or doc["schema_version"] != 1
                    or digest({k: v for k, v in doc.items() if k != "sha256"}) != doc["sha256"]):
                raise ValueError("Require distinct complete revision records")
            files = doc["files"]
            plan = [{k: row[k] for k in ("path", "sha256", "size_bytes")} for row in files]
            if file_plan(plan, sum(row["size_bytes"] for row in files)) != plan:
                raise ValueError("Require the ordered artifact inventory")
            for row in files:
                version_identity(row["version_id"])
                if not isinstance(row["object_key"], str) or not row["object_key"]:
                    raise ValueError("Missing object binding")
            self.records[ref] = doc

    def resolve(self, project, ref):
        parse_ref(ref, project)
        self.used.add(ref)
        return self.records[ref]


def _request(config, profile, envelope, revisions):
    validate_envelope(envelope)
    handler = envelope["handler"]
    if (config.artifact_backend != "s3" or handler not in {"service.native", "service.native_preflight"}
            or not profile.model_artifact or not profile.source_artifact):
        raise ValueError("Expected an object-backed paired native execution or preflight")
    protocol = AttemptProtocol(None, config)
    protocol.artifacts = SavedRevisions(revisions)
    request = protocol.frozen_request(handler=handler, payload=envelope["payload"], profile_id=profile.id)
    bound = dict(request, run_id=envelope["run_id"], scope=envelope["scope"])
    original = {k: v for k, v in envelope.items()
                if k not in {"schema", "request_sha256", "attempt_id", "fencing_token"}}
    if (document_digest(bound) != envelope["request_sha256"] or document_digest(original) != document_digest(bound)
            or protocol.artifacts.used != protocol.artifacts.records.keys()):
        raise ValueError("The worker request and supplied immutable revisions must agree")
    aid = envelope["attempt_id"]
    name = dns_label("sim-" + aid.removeprefix("attempt-"))
    return dict(attempt_id=aid, job_name=name, request_sha256=envelope["request_sha256"], envelope=envelope)


def _calibrated_nodes(calibration, profile, node):
    if calibration is None:
        return None
    if not profile.gpu_class.paired_time_slicing:
        raise ValueError("Only an original shared request may use the shared GPU calibration")
    report = pinned(*calibration)
    status = report["gpu_profiles"][profile.id]
    bindings = report["gpu_node_bindings"].get(profile.sha256)
    if (status["profile_sha256"] != profile.sha256 or status["blocked_by"] is not None
            or not isinstance(bindings, dict) or sorted(bindings) != status["fitting_nodes"]
            or bindings.get(node["metadata"]["name"]) != gpu_node_digest(node)):
        raise ValueError("Shared profile or node does not match the pinned GPU calibration")
    if "gpu_node_slots" in report:
        # New dispatches pin a single destination while holding the pool lock.
        # Older captures used every eligible destination and must replay as recorded.
        name = node["metadata"]["name"]
        limits = report["gpu_node_slots"]
        if not isinstance(limits, dict) or type(limits.get(name)) is not int or limits[name] != 1:
            raise ValueError("Expected one paired slot on the selected node in the GPU calibration")
        return {name: bindings[name]}
    return bindings


def _project(envelope, revision, options):
    options = dict(options)
    calibration = options.pop("calibration", None)
    draft, (node, plugin, document, _, values, site) = plan_gpu_probe._prepare(for_request=True, **options)
    if draft["status"] != "review-required":
        raise ValueError("Require an uncontested diagnostic projection with complete capacity evidence")
    config = site or ClusterConfiguration.from_dict(values["clusterConfiguration"])
    profile = config.profiles[document["id"]]
    attempt = _request(config, profile, pinned(*envelope), revision)
    bindings = _calibrated_nodes(calibration, profile, node)
    renderer = OfflineRenderer(config, object_ca=values.get("objectCAConfigMap") or None, node_bindings=bindings)
    business = renderer._manifest(attempt)
    renderer._validate_pod_spec(attempt, business["spec"]["template"])
    original = business["spec"]["template"]["spec"]
    probe = None if profile.gpu_class.paired_time_slicing else draft["job"]["spec"]["template"]["spec"]
    devices = projected_devices(profile, probe, audit_gpu_pair._plans(profile), business=original)
    pins = dict(envelope=envelope[1], revisions=sorted(h for _, h in revision))
    if profile.gpu_class.paired_time_slicing:
        if bindings is not None:
            pins["calibration"] = calibration[1]
        # Only the real pool's affinity and device declarations belong in the shared Job.
        trial = business
        pins.update(snapshot=digest(draft), shared=digest(business))
        schema = "sim-platform-shared-request.v1"
    else:
        trial = deepcopy(business)
        pod = trial["spec"]["template"]["spec"]
        pod.update(plan_gpu_probe.trial_placement(node, profile))
        for container in pod["containers"]:
            for kind in ("requests", "limits"):
                amounts = container["resources"][kind]
                amounts[check_gpu_pair.SHARED] = amounts.pop(check_gpu_pair.GPU)
        pins.update(diagnostic=digest(draft), exclusive=digest(business), trial=digest(trial))
        schema = "sim-platform-paired-request.v1"
    report = dict(schema=schema, projection_sha256=digest(pins), inputs=pins,
                  devices=devices, observations="not-checked", admission=False, submitted=False,
                  deployed=False, qualified=False, reuse_authorized=False, object_bytes_verified=False,
                  physical_release_verified=False)
    if profile.gpu_class.paired_time_slicing:
        report["shared_profile_sha256"] = profile.sha256
    return report, trial, attempt, (node, plugin, document, values, config, bindings)


def _compare(job, pod, trial, renderer, attempt):
    expected = trial["metadata"]
    meta = job["metadata"]
    if meta["name"] != expected["name"] or meta["namespace"] != expected["namespace"]:
        raise ValueError("Unexpected Job name or namespace")
    template = job["spec"]["template"]
    for obj in (job, template, pod):
        for field in ("labels", "annotations"):
            if not expected[field].items() <= obj["metadata"][field].items():
                raise ValueError("Observed request differs from the previously frozen trial")
    for obj in (template, pod):
        renderer._validate_pod_spec(attempt, obj)


def check(*, envelope, revision, projection_sha256=None, records=None, **options):
    if records is None and projection_sha256 is None:
        return _project(envelope, revision, options)[0]
    return _verified_trial(envelope=envelope, revision=revision, projection_sha256=projection_sha256,
                           records=records, **options)[0]


def _verified_trial(*, envelope, revision, projection_sha256, records, **options):
    """Keep the checked originals available for offline comparison. Only the report is public."""
    report, trial, attempt, context = _project(envelope, revision, options)
    if report["projection_sha256"] != projection_sha256 or not records:
        raise ValueError("Require the pre-trial projection pin and complete records")
    initial, plugin, document, values, config, bindings = context
    obs = pinned(*records)
    if (set(obs) != {"active", "finished", "drained", "witness", "cancelled"}
            or type(obs["cancelled"]) is not bool):
        raise ValueError("Expected three phases and an independent witness")
    active, done, drained = (obs[name] for name in ("active", "finished", "drained"))
    shared = config.profiles[document["id"]].gpu_class.paired_time_slicing
    node = active["node"]
    if bindings is not None:
        expected = bindings[initial["metadata"]["name"]]
        if any(gpu_node_digest(phase["node"]) != expected for phase in (active, done, drained)):
            raise ValueError("Node changed since the pinned GPU calibration")
    memory = check_gpu_pair.GPU + ".memory"
    if (any(node["metadata"][k] != initial["metadata"][k] for k in ("name", "uid"))
            or shared and node["metadata"]["labels"][memory] != initial["metadata"]["labels"][memory]):
        raise ValueError("Node identity changed since preparation")
    inventories = [pinned(*options["pod_inventory"]), active["pods"], done["pods"], drained["pods"]]
    if len({p["metadata"]["resourceVersion"] for p in inventories}) != 4:
        raise ValueError("Require a distinct full Pod list for each phase")
    warmup = attempt["envelope"]["payload"]["invocation"].get("warmup", {})
    witness = obs["witness"]
    result = audit_gpu_pair.audit(
        node, plugin, document, options["reserve_vram_mib"], witness, active["pods"], done["node"], done["pods"],
        trial_values=values, priority_class=pinned(*options["priority_class"]),
        protected_namespaces=options["protect_namespace"], active_job=active["job"], finished_job=done["job"],
        expected_warmup_seconds=warmup.get("idle_seconds", 0), require_node_binding=not shared,
        shared_attempt=attempt if shared else None, node_bindings=bindings,
        runtime_class=options.get("runtime_class"), cancelled=obs["cancelled"],
        drained_node=drained["node"], drained_pods=drained["pods"])
    end = "cancellation" if obs["cancelled"] else "drain"
    if (any(result[k]["state"] != "matches-observations" for k in ("trial_contract", "job_contract", end))
            or result["runtime_image_ids"] != "stable" or result["final_node_projection"] != "matches"
            or result["device_windows"]["state"] != "no-overlap-in-snapshots"
            or result[end]["original_pod_absent"] is not True):
        raise ValueError("Incomplete or inconsistent trial evidence")
    renderer = OfflineRenderer(config, expected=trial)
    for phase in (active, done):
        pod, = (v for v in phase["pods"]["items"] if v["metadata"]["uid"] == witness["pod_uid"])
        _compare(phase["job"], pod, trial, renderer, attempt)
    report.update(observations="matches-frozen-request", records_sha256=records[1], cancelled=obs["cancelled"],
                  original_pod_absent=True, terminal_phase=result["terminal_phase"], exit_codes=result["exit_codes"])
    if shared:
        report["startup"] = result["startup"]
        if result["startup"]["state"] != "matches-bootstrap":
            report["observations"] = "blocked"
    return report, attempt["envelope"], {"node": initial, "pods": inventories[0]}, obs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    plan_gpu_probe.add_inputs(parser)
    parser.add_argument("--envelope", required=True, nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--revision", required=True, action="append", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--records", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--calibration", nargs=2, metavar=("FILE", "SHA256"),
                        help="Original configure_cluster_pools report of the shared attempt")
    parser.add_argument("--projection-sha256")
    try:
        result = check(**vars(parser.parse_args(argv)))
    except (OSError, KeyError, IndexError, TypeError, AttributeError, ValueError, AttemptFenced, RecursionError):
        parser.error("Check the trial projection, frozen request, revision files and observation pins")
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return int(result["observations"] == "blocked")


if __name__ == "__main__":
    raise SystemExit(main())
