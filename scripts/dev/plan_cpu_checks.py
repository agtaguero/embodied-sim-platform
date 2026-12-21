"""Draft CPU pilot Jobs or compare complete saved observations. No cluster access or approval."""

import argparse
import hashlib
from ipaddress import IPv4Address, IPv6Address, ip_address
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import image_promotion, pilot_image_checks, plan_image_release as release
    from . import review_cpu_pilot as pilot, site_build_evidence as evidence
else:
    import image_promotion
    import pilot_image_checks
    import plan_image_release as release
    import review_cpu_pilot as pilot
    import site_build_evidence as evidence


ROLE = "sim-platform.io/qualification-role"
CONTAINER = "sim-platform.io/qualification-container"
REVIEW = "sim-platform.io/cpu-review-sha256"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SHA = re.compile("[a-f0-9]{64}")


def _target(authority, namespace):
    # An unqualified first path component could select the default public registry instead.
    match = re.fullmatch(r"([a-z0-9.-]+|\[[0-9a-f:]+\])(?::([1-9][0-9]{0,4}))?", authority)
    if not match or not LABEL.fullmatch(namespace):
        raise ValueError("Use a candidate registry host[:port] and a namespace label")
    host, port = match.groups()
    if (port and int(port) > 65535 or any(len(f"{authority}/sim-platform-build/{r}") > 255 for r in pilot.ROLES)):
        raise ValueError("Invalid candidate registry authority")
    if host.startswith("["):
        IPv6Address(host[1:-1])
    elif re.fullmatch("[0-9.]+", host):
        IPv4Address(host)
    elif (not all(LABEL.fullmatch(part) for part in host.split("."))
          or not port and "." not in host and host != "localhost"):
        raise ValueError("Expected an explicit registry authority")


def _verify_review(root, report, plan):
    """Cross-check the pinned review summary. Only review_cpu_pilot checks the actual OCI bytes."""
    lock, proof, oci = plan["rebuild"], report["evidence"], report["oci"]
    commit = lock["source_commit"]
    roles = set(pilot.ROLES)
    if (report.keys() != {"schema", "status", "source_commit", "plan", "plan_fingerprint", "evidence", "oci",
                          "qualified", "deployed"}
            or report["schema"] != "sim-platform-cpu-pilot-review.v1" or report["status"] != "review-required"
            or report["qualified"] is not False or report["deployed"] is not False
            or report["source_commit"] != commit or report["plan_fingerprint"] != release.fingerprint(plan)
            or plan.keys() != {"revision", "images", "rebuild"} or plan["revision"] != "r1"
            or lock.keys() != {"state_sha256", "source_commit", "builds"} or plan["images"].keys() != roles
            or proof.keys() != {"batch_sha256", "limits_sha256", "inputs_sha256", "receipts", "catalog_chain"}
            or proof["receipts"].keys() != roles or not isinstance(proof["catalog_chain"], list)
            or not proof["catalog_chain"] or not all(SHA.fullmatch(s) for s in (
                proof["batch_sha256"], proof["limits_sha256"], proof["inputs_sha256"], *proof["catalog_chain"]))
            or oci["schema"] != "sim-platform-local-store-check.v1" or oci["diff_ids_checked"] is not True
            or oci["docker"] is not None or any(oci[key] is not False for key in ("loaded", "deployed", "deleted"))
            or oci["layer_digests_checked"] is not True or len(oci["images"]) != len(roles)):
        raise ValueError("Expected a complete initial CPU review and its r1 plan")
    evidence._same(report["plan"], plan, "reviewed plan")
    changes = release.verify_plan(root, None, plan)
    date = release.build.git(root, "show", "-s", "--format=%cs", commit).replace("-", "")
    configs = {}
    for role, manifest in plan["images"].items():
        build, pins = lock["builds"][role], proof["receipts"][role]
        tag = f"sim-platform-build/{role}:build-{date}-g{commit[:12]}-{build['inputs_sha256'][:12]}"
        row = oci["images"][tag]
        if (build.keys() != {"inputs_sha256", "receipt_sha256"}
                or pins.keys() != {"staged_sha256", "local_sha256", "sealed_sha256"}
                or not all(SHA.fullmatch(s) for s in (*build.values(), *pins.values()))
                or row["source_commit"] != commit or row["role"] != role
                or row["receipt_sha256"] != pins["sealed_sha256"] or row["manifest"] != manifest
                or not release.inventory.DIGEST.fullmatch(manifest)
                or not release.inventory.DIGEST.fullmatch(row["config"]) or row["config"] == manifest):
            raise ValueError("Inconsistent reviewed CPU build for " + role)
        configs[role] = row["config"]
    return configs, changes


def _job(role, ref, namespace, plan_hash, review_hash, *, stage_hash=None):
    argv = pilot_image_checks.command(role)
    annotations = {image_promotion.QUALIFICATION_PLAN: plan_hash, REVIEW: review_hash}
    if stage_hash is not None:
        annotations[image_promotion.QUALIFICATION_STAGE] = stage_hash
    metadata = dict(namespace=namespace, labels={ROLE: role}, annotations={**annotations, CONTAINER: role})
    budget = {"cpu": "1", "memory": "512Mi", "ephemeral-storage": "128Mi"}
    container = dict(
        name=role, image=ref, imagePullPolicy="IfNotPresent", command=argv[:1], args=argv[1:],
        resources=dict(requests=budget, limits=budget.copy()),
        securityContext=dict(allowPrivilegeEscalation=False, privileged=False,
                             readOnlyRootFilesystem=True, capabilities={"drop": ["ALL"]}),
        volumeMounts=[dict(name="scratch", mountPath="/tmp")],
    )
    pod = dict(
        restartPolicy="Never", automountServiceAccountToken=False, enableServiceLinks=False,
        nodeSelector={"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"},
        securityContext=dict(runAsNonRoot=True, runAsUser=1000, runAsGroup=1000, fsGroup=1000,
                             seccompProfile=dict(type="RuntimeDefault")),
        containers=[container], volumes=[dict(name="scratch", emptyDir=dict(sizeLimit="64Mi"))],
    )
    template = dict(metadata=dict(annotations=annotations, labels={ROLE: role}), spec=pod)
    job = dict(apiVersion="batch/v1", kind="Job", metadata=metadata,
               spec=dict(parallelism=1, completions=1, backoffLimit=0, activeDeadlineSeconds=180, template=template))
    # Job templates are immutable. The check program and candidate endpoint can
    # change independently of the r1 plan. Review still compares every required field.
    metadata["name"] = f"sim-cpu-{role}-{release.fingerprint(job)[:16]}"
    return job


def _jobs(authority, namespace, proposal, plan_hash, review_hash, *, stages=None):
    if stages is not None and (sorted(stages) != list(pilot.ROLES)
                               or any(not isinstance(pin, str) or not SHA.fullmatch(pin) for pin in stages.values())):
        raise ValueError("Expected all three CPU staging record digests")
    return {role: _job(role, f"{authority}/sim-platform-build/{role}@{proposal['images'][role]}",
                       namespace, plan_hash, review_hash, stage_hash=stages[role] if stages else None)
            for role in pilot.ROLES}


def _check_pod(actual, expected):
    # Controllers add labels and kubelet placement details. Compare the fixed execution and isolation fields.
    meta = actual["metadata"]
    spec = actual["spec"]
    if (meta["labels"][ROLE] != expected["metadata"]["labels"][ROLE]
            or any(meta.get("annotations", {}).get(k) != v for k, v in expected["metadata"]["annotations"].items())
            or any(spec.get(k) for k in ("initContainers", "ephemeralContainers", "hostNetwork", "hostPID",
                                         "hostIPC", "shareProcessNamespace", "resourceClaims", "resources"))
            or len(spec["containers"]) != 1):
        raise ValueError("Unexpected Pod identity or execution profile")
    container = dict(spec["containers"][0])
    for field, default in (("terminationMessagePath", "/dev/termination-log"), ("terminationMessagePolicy", "File")):
        if container.get(field) == default:
            del container[field]
    selected = {k: spec[k] for k in expected["spec"]}
    selected["containers"] = [container]
    evidence._same(selected, expected["spec"], "fixed CPU check and Pod isolation")


def _replay(expected, job, listing, config, token):
    meta, spec = expected["metadata"], expected["spec"]
    role = meta["labels"][ROLE]
    pods = listing["items"]
    if (job["apiVersion"] != "batch/v1" or listing["apiVersion"] != "v1"
            or listing["kind"] not in {"List", "PodList"}
            or any(listing.get("metadata", {}).get(k) for k in ("continue", "remainingItemCount"))
            or not isinstance(pods, list) or len(pods) != 1
            or pods[0]["kind"] != "Pod" or pods[0]["apiVersion"] != "v1"
            or any(job["metadata"].get("annotations", {}).get(k) != v for k, v in meta["annotations"].items())
            or job["spec"].get("suspend") or job["status"].get("failed") or job["status"].get("terminating")
            or len(pods[0]["status"]["containerStatuses"]) != 1):
        raise ValueError("Expected one complete CPU Job and its single Pod")
    evidence._same(pods[0]["status"]["containerStatuses"][0]["restartCount"], 0, "Pod restart count")
    for key in spec.keys() - {"template"}:
        evidence._same(job["spec"][key], spec[key], "Job " + key)
    # Two observations that agree with one another could still have skipped the actual checks.
    stage = meta["annotations"].get(image_promotion.QUALIFICATION_STAGE)
    for observed in (job["spec"]["template"], pods[0]):
        if stage is None and image_promotion.QUALIFICATION_STAGE in observed["metadata"].get("annotations", {}):
            raise ValueError("Unexpected staging record on an unbound CPU draft")
        _check_pod(observed, spec["template"])
    ref = spec["template"]["spec"]["containers"][0]["image"]
    result = image_promotion.acceptance_pods(job, pods, meta["namespace"], meta["name"], role, ref,
                                            {ref.split("@")[1], config}, plan_sha256=token, stage_sha256=stage)
    _image_id(result["imageID"], ref, config)
    return result


def _image_id(image_id, ref, config):
    # Some runtimes report the config ID, others report a pullable reference.
    # A named reference must still identify the expected registry and repository.
    value = re.sub(r"^(?:docker-pullable|containerd|docker)://", "", image_id)
    if value not in (ref, config, ref.split("@")[1]):
        raise ValueError("Wrong runtime identity for the CPU candidate")


def _distinct(seen, result):
    for uid in (result["jobUID"], result["podUID"]):
        if not isinstance(uid, str) or not uid or uid.strip() != uid or uid in seen:
            raise ValueError("Expected distinct Job and Pod identities across all roles")
        seen.add(uid)


def _api_targets(endpoints):
    # The Chart has one Kubernetes port. A CNI that needs several ports needs a separate site review.
    peers, ports = set(), set()
    for host, port in endpoints:
        if "%" in host or not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535:
            raise ValueError("Expected an API endpoint IP and port")
        ip = ip_address(host)
        if (ip.is_unspecified or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None
                or isinstance(ip, IPv4Address) and (ip.is_reserved or int(ip) < 2**24)):
            raise ValueError("Expected a routable API endpoint")
        peers.add(f"{ip}/{ip.max_prefixlen}")
        ports.add(int(port))
    if len(ports) != 1 or len(peers) != len(endpoints):
        raise ValueError("Expected distinct API IPs sharing one port")
    return [{"ipBlock": {"cidr": peer}} for peer in sorted(peers)], ports.pop()


def _dedicated(namespace, system):
    if namespace in {system, "sim-local-jobs", "sim-local-data", "default"} or namespace.startswith("kube-"):
        raise ValueError("Use a dedicated qualification namespace")


def _workstation(jobs, endpoints, namespace, controller_data_claim):
    """Bind the local seed example to these exact checks, without using live or private settings."""
    from local_platform.cluster_execution.configuration import ClusterConfiguration
    from local_platform.cluster_execution.protocol import AttemptProtocol

    _dedicated(namespace, "sim-local-system")
    path = Path(__file__).resolve().parents[2] / "config/kubernetes/workstation-cpu.example.json"
    if not path.is_file() or path.resolve() != path:
        raise ValueError("Expected the local workstation example")
    raw = path.read_bytes()
    values = json.loads(raw)
    refs = {role: job["spec"]["template"]["spec"]["containers"][0]["image"] for role, job in jobs.items()}
    values["images"] = {name: refs[name] for name in ("control", "web")}
    profile, = values["clusterConfiguration"]["profiles"]
    profile["image"] = refs["worker-data"]
    policy = values["networkPolicy"]
    policy["kubernetesPeers"], policy["kubernetesPort"] = _api_targets(endpoints)
    values["releaseImageBindings"] = image_promotion.image_bindings(values)
    cluster = ClusterConfiguration.from_dict(values["clusterConfiguration"])
    worker, = cluster.profiles.values()
    protocol = AttemptProtocol(None, cluster)
    for route, handler in (("dataset_import", "cli.dataset_transfer"), ("dataset_import", "dataset.import_inspected"),
                           ("dataset_download", "cli.dataset_transfer"), ("dataset_inspection", "dataset.inspect"),
                           ("dataset_preview", "dataset.preview")):
        protocol.resolve_profile(route, handler)
    seed = dict(release="sim-local", namespace="sim-local-system", template_sha256=hashlib.sha256(raw).hexdigest(),
                worker_profile_sha256=worker.sha256, values=values, rendered=False, site_verified=False)
    if controller_data_claim is not None:
        import yaml
        from local_platform.cluster_execution.models import dns_label
        from scripts.dev.plan_workstation_storage import workspace

        # The storage planner reads JSON before Helm merges defaults. Carry exactly the budgets
        # used by this chart and never infer the name of a persistent business volume.
        defaults = path.parent / "chart/values.yaml"
        if defaults.resolve() != defaults or not defaults.is_file():
            raise ValueError("Expected ordinary workstation chart defaults")
        raw_defaults = defaults.read_bytes()
        try:
            values["resources"] = yaml.safe_load(raw_defaults)["resources"]
        except yaml.YAMLError as exc:
            raise ValueError("Invalid workstation chart defaults") from exc
        values["controllerDataClaim"] = dns_label(controller_data_claim, "controller volume claim")
        seed["chart_defaults_sha256"] = hashlib.sha256(raw_defaults).hexdigest()
        seed["ephemeral_bytes"] = workspace(values)
    return seed


def report(jobs, plan_hash, review_hash, replayed=()):
    return dict(schema="sim-platform-cpu-checks.v1", status="review-required", jobs=jobs,
                plan_sha256=plan_hash, review_sha256=review_hash, replayed=sorted(replayed),
                network_isolation_verified=False, qualified=False, approved=False, submitted=False, deployed=False)


def draft(root, *, review, plan, candidate_pull, namespace, replay=(), workstation_api=(), controller_data_claim=None):
    """Return plain Job drafts. Saved JSON comparisons can never authorize qualification or submission."""
    _target(candidate_pull, namespace)
    if controller_data_claim is not None and not workstation_api:
        raise ValueError("A controller volume requires workstation values")
    if replay and sorted(r[0] for r in replay) != sorted(pilot.ROLES):
        raise ValueError("Supply observations for all three roles exactly once or none")
    reviewed, proposal = evidence._read(*review), evidence._read(*plan)
    configs, _ = _verify_review(root, reviewed, proposal)
    # Offline replay can check saved Job annotations for consistency. Only the
    # publisher derives live expectations from the site's own staging records.
    observations = {role: (evidence._read(job, job_hash), evidence._read(pods, pods_hash))
                    for role, job, job_hash, pods, pods_hash in replay}
    key = image_promotion.QUALIFICATION_STAGE
    stages = {role: job["metadata"]["annotations"][key] for role, (job, _) in observations.items()
              if key in job["metadata"]["annotations"]}
    jobs = _jobs(candidate_pull, namespace, proposal, plan[1], review[1], stages=stages or None)
    seen = set()
    for role, (job, pods) in observations.items():
        result = _replay(jobs[role], job, pods, configs[role], plan[1])
        _distinct(seen, result)
    result = report(jobs, plan[1], review[1], observations)
    if workstation_api:
        result["workstation"] = _workstation(jobs, workstation_api, namespace, controller_data_claim)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("review", "plan"):
        parser.add_argument("--" + key, required=True, nargs=2, metavar=("FILE", "SHA256"),
                            help="Absolute JSON file and SHA-256 of the exact file bytes")
    parser.add_argument("--candidate-pull", required=True, metavar="HOST[:PORT]")
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--workstation-api", nargs=2, action="append", default=[], metavar=("IP", "PORT"),
                        help="Also draft sim-local seed values. Supply each CNI-visible API IP and the same port.")
    parser.add_argument("--controller-data-claim",
                        help="With --workstation-api, bind a proposed control PVC and include chart resource budgets.")
    parser.add_argument("--replay", nargs=5, action="append", default=[],
                        metavar=("ROLE", "JOB", "JOB_SHA256", "PODS", "PODS_SHA256"),
                        help="Saved Job and Pod list JSON, once for each role. Does not issue a proof.")
    args = parser.parse_args(argv)
    if args.workstation_api and not __package__:
        parser.error("For workstation values run python3 -m scripts.dev.plan_cpu_checks from the project root")
    try:
        result = draft(release.build.ROOT, **vars(args))
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError,
            RuntimeError, subprocess.SubprocessError):
        parser.error("Cannot match the pinned initial CPU review, plan, target, workstation or Job and Pod observations")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
