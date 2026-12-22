"""Compare release pins with Helm values, running workloads and registered model identities."""

import hashlib
from functools import partial
from ipaddress import IPv4Address, IPv6Address
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

if __package__:
    from .release_registry import split_ref
    from . import release_compose, release_helm, release_workloads
else:
    from release_registry import split_ref
    import release_compose
    import release_workloads
    import release_helm


LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def qualification_target(authority, namespace, roles, *, occupied=()):
    """Require an unambiguous pull target and an isolated namespace before saving any output."""
    if not isinstance(authority, str) or not isinstance(namespace, str):
        raise ValueError("Supply a candidate pull address and qualificationNamespace")
    # An unqualified first path component could select the default public registry instead.
    match = re.fullmatch(r"([a-z0-9.-]+|\[[0-9a-f:]+\])(?::([1-9][0-9]{0,4}))?", authority)
    if not match or not LABEL.fullmatch(namespace):
        raise ValueError("Use a candidate registry host[:port] and a namespace label")
    host, port = match.groups()
    if (port and int(port) > 65535 or any(len(f"{authority}/sim-platform-build/{r}") > 255 for r in roles)):
        raise ValueError("Invalid candidate registry authority")
    if host.startswith("["):
        IPv6Address(host[1:-1])
    elif re.fullmatch("[0-9.]+", host):
        IPv4Address(host)
    elif (not all(LABEL.fullmatch(part) for part in host.split("."))
          or not port and "." not in host and host != "localhost"):
        raise ValueError("Expected an explicit registry authority")
    if (namespace in {"sim-local-system", "sim-local-jobs", "sim-local-data", "default"}
            or namespace in occupied or namespace.startswith("kube-")):
        raise ValueError("Use a dedicated qualification namespace")


def command_json(args):
    return json.loads(subprocess.check_output(args))

def pin(authority, role, digest):
    return f"{authority}/sim-platform/{role.split('/')[0]}@{digest}"

def records(state):
    return {key: split_ref(row["source"])[1] for key, row in state["current"]["images"].items()}

def runtime_ids(registry, repo, digests):
    found = set(digests)
    for digest in digests:
        doc = json.loads(registry.manifest(repo, digest)[2])
        if "config" in doc:
            found.add(doc["config"]["digest"])
    return found

def observed_digest(status):
    match = re.search(r"(sha256:[a-f0-9]{64})$", status.get("imageID", ""))
    return match.group(1) if match else None


def remove_service_account_mount(spec, containers):
    """Ignore only the Kubernetes service account volume and mounts added at Pod admission."""
    volume = spec["volumes"].pop()
    name = volume["name"]
    expected = dict(name=name, projected=dict(defaultMode=420, sources=[
        {"serviceAccountToken": {"expirationSeconds": 3607, "path": "token"}},
        {"configMap": {"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}},
        {"downwardAPI": {"items": [{"path": "namespace", "fieldRef": {
            "apiVersion": "v1", "fieldPath": "metadata.namespace"}}]}},
    ]))
    if (not re.fullmatch(r"kube-api-access-[a-z0-9]+", name)
            or json.dumps(volume, sort_keys=True) != json.dumps(expected, sort_keys=True)):
        raise ValueError("Unexpected service account projection")
    for container in containers:
        mount = container["volumeMounts"].pop()
        if (mount.get("readOnly") is not True or mount != dict(
                name=name, mountPath="/var/run/secrets/kubernetes.io/serviceaccount", readOnly=True)):
            raise ValueError("Unexpected service account token mount")


def image_bindings(values):
    """Use stable profile IDs so a reorder cannot transfer a legacy exception."""
    config = values["clusterConfiguration"]
    result = {"images/" + k: v for k, v in values["images"].items()}
    for k, v in config.get("input_staging_images", {}).items():
        result["staging/" + k] = v
    for profile in config["profiles"]:
        prefix = "profile/" + profile["id"]
        if prefix in result:
            raise ValueError(f"Duplicate profile {prefix}")
        result[prefix] = profile["image"]
        topology = profile.get("topology")
        if isinstance(topology, dict):
            for k, v in topology.items():
                if k.endswith("_image"):
                    result[prefix + "/" + k] = v
    # Fail closed if a future image consumer has not been bound to its own stable key.
    def pins(value):
        if isinstance(value, dict):
            return set().union(*(pins(v) for v in value.values()))
        if isinstance(value, list):
            return set().union(*(pins(v) for v in value))
        return {value} if isinstance(value, str) and "@sha256:" in value else set()
    if pins(config) - set(result.values()):
        raise ValueError("Unregistered image field in the cluster configuration")
    return result

def image_overlay(values):
    """Keep the private Helm overlay small and bind all managed image consumers."""
    result = {"releaseImageBindings": image_bindings(values)}
    for key in ("releaseWorkloadImages", "releaseHelmValues"):
        if key in values and not isinstance(values[key], dict):
            raise ValueError("Expected image bindings by target: " + key)
        if values.get(key):
            result[key] = values[key]
    return result


def bindings_digest(revision, overlay):
    body = json.dumps([revision, overlay], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(body.encode()).hexdigest()


def site_for_revision(site, values):
    """Match an installed Helm revision to the consumers enrolled in its recorded values."""
    result = dict(site)
    for field, recorded, registry in (("releaseWorkloads", "releaseWorkloadImages", release_workloads),
                                      ("releaseHelm", "releaseHelmValues", release_helm)):
        targets = registry.targets(site)
        keys = values.get(recorded, {}).keys()
        unknown = keys - targets.keys()
        if unknown:
            raise ValueError(f"Historical release has unregistered {field} consumers: {sorted(unknown)}")
        result[field] = [targets[key] for key in keys]
    return result


def check_recovery_images(release, values, legacy=None):
    """A snapshot checksum alone cannot identify which site's release it came from."""
    images = release["images"]
    identities = {(key.split("/")[0], split_ref(row["source"])[1]) for key, row in images.items()}

    def check(binding, ref, aliases=None):
        old = (aliases or {}).get(binding)
        if old:
            key = old["key"]
            if (key not in images or old["legacy"] != ref or ref.partition("/")[2] != images[key]["source"]
                    or not old["canonical"].endswith(pin("", key, split_ref(images[key]["source"])[1]))):
                raise ValueError("Legacy recovery image differs from its accepted binding")
            ref = old["canonical"]
        role, separator, digest = ref.rpartition("/")[2].partition("@")
        if binding in {"images/control", "images/web"}:
            required = binding.split("/")[1]
            if role != required or required not in images or split_ref(images[required]["source"])[1] != digest:
                raise ValueError("Recovery service differs from its accepted image")
        if not separator or (role, digest) not in identities:
            raise ValueError("Recovery image differs from its accepted release role or digest")

    def selection(data, aliases=None):
        bindings = image_bindings(data)
        if data.get("releaseImageBindings") and data["releaseImageBindings"] != bindings:
            raise ValueError("Recovery image bindings differ from the recorded values")
        for binding, ref in bindings.items():
            check(binding, ref, aliases)

    selection(values, legacy)
    for auxiliary in values.get("releaseHelmValues", {}).values():
        selection(auxiliary)
    for ref in values.get("releaseWorkloadImages", {}).values():
        check("workload", ref)


def check_values(site, state, values, legacy=None):
    digests = records(state)
    pins = {key: pin(site["formal"]["pull"], key, digest) for key, digest in digests.items()}
    canonical = set(pins.values())
    external = {pins[k] for k in site.get("externalWorkloads", {}) if k in pins}
    if "releaseWorkloadImages" in values:
        external.update(release_workloads.selected(site, state, values).values())
    if "releaseHelmValues" in values:
        for key, selection in release_helm.selected(site, values).items():
            for position, image in image_bindings(selection).items():
                if image not in canonical or (position in {"images/control", "images/web"}
                                              and image != pins[position.split("/")[1]]):
                    raise ValueError(f"Unexpected auxiliary release image at {key}/{position}: {image}")
                external.add(image)
    used, remaining = set(), {}
    for binding, ref in image_bindings(values).items():
        allowed = (legacy or {}).get(binding)
        if ref in canonical:
            target = ref
        elif allowed and ref == allowed["legacy"] and pins.get(allowed["key"]) == allowed["canonical"]:
            target = allowed["canonical"]
            remaining[binding] = allowed
        else:
            raise ValueError(f"Image outside this release at {binding}: {ref}")
        if binding in {"images/control", "images/web"} and target != pins[binding.split("/")[1]]:
            raise ValueError(f"Incorrect release role at {binding}")
        used.add(target)
    if used | external != canonical:
        raise ValueError("The release and the selected control, worker, paired and staging images differ")
    return remaining

def verify_models(site, values, before=None):
    script = Path(__file__).with_name("check_release_model_bindings.py").read_text()
    result = subprocess.check_output([*site["kubectl"], "-n", site["namespace"], "exec", "-i",
                                      "deployment/" + site["release"] + "-api", "--", "python", "-B", "-c", script],
                                     input=json.dumps({"after": values["clusterConfiguration"], "before": before}).encode())
    return json.loads(result)

def _verify_configuration(template, component, configuration):
    """A controller can keep the same image across a worker-only rollout."""
    checksum, config_map, pilot_claim = configuration
    web = component == "web"
    annotation = "checksum/web-config" if web else "checksum/cluster-config"
    spec = template["spec"]
    volume, directory = ("proxy", "/etc/sim-platform/web") if web else ("config", "/etc/sim-platform")
    containers = [c for c in spec["containers"] if c["name"] == component]
    sources = [v.get("configMap", {}) for v in spec.get("volumes", []) if v["name"] == volume]
    if (template["metadata"].get("annotations", {}).get(annotation) != checksum
            or len(containers) != 1 or len(sources) != 1 or sources[0].get("name") != config_map
            or sources[0].get("items") or sources[0].get("optional")):
        raise ValueError(f"Unexpected release configuration for {component}")
    container = containers[0]
    mounts = [m for m in container.get("volumeMounts", []) if m["mountPath"] == directory
              or m["mountPath"].startswith(directory + "/")]
    if (len(mounts) != 1 or mounts[0]["name"] != volume or mounts[0]["mountPath"] != directory
            or mounts[0].get("readOnly") is not True or mounts[0].get("subPath") or mounts[0].get("subPathExpr")):
        raise ValueError(f"Incorrect configuration mount for {component}")
    if not web:
        paths = [e.get("value") for e in container.get("env", []) if e["name"] == "SIM_PLATFORM_CLUSTER_CONFIG"]
        if paths != [directory + "/cluster.json"]:
            raise ValueError(f"Unexpected configuration path for {component}")
    if component == "orchestrator" and pilot_claim:
        root = "/var/lib/sim-platform"
        paths = [e.get("value") for e in container["env"] if e["name"] == "SIM_PLATFORM_DATA"]
        sources = [v.get("persistentVolumeClaim", {}) for v in spec["volumes"] if v["name"] == "controller-data"]
        mounts = [m for m in container["volumeMounts"] if m["name"] == "controller-data"
                  or m["mountPath"] == root or m["mountPath"].startswith(root + "/")]
        if (paths != [root] or len(sources) != 1 or sources[0].get("claimName") != pilot_claim
                or sources[0].get("readOnly") or len(mounts) != 1 or mounts[0]["name"] != "controller-data"
                or mounts[0]["mountPath"] != root or mounts[0].get("subPath") != "platform"
                or mounts[0].get("subPathExpr") or mounts[0].get("readOnly")):
            raise ValueError("The CPU pilot controller must use the verified writable data mount")


def chart_reader():
    # Planning and offline receipt verification also import this module with -S.
    # Load the site-only reader before any Helm or journal mutation.
    try:
        import yaml
    except ImportError:
        raise ValueError("Release readback requires PyYAML from config/requirements/local.lock.txt") from None
    if not callable(getattr(yaml, "safe_load_all", None)):
        raise ValueError("Release readback requires the PyYAML safe loader")
    return yaml


def _chart_workloads(target, version, values, kubectl, registry, digests, pilot_claim=None, *, candidate_check=None):
    """Pin each template and live Pod to the Helm revision, even when both have drifted."""
    yaml = chart_reader()

    recovery = release_helm.recovery_inputs(target, version, values)
    release = target["release"]
    components = {"api": "control", "orchestrator": "control", "web": "web"}
    proxy = release + "-web-proxy"
    expected = {("Deployment", release + "-" + name) for name in components} | {("ConfigMap", proxy)}
    if candidate_check:
        expected.add(("ConfigMap", values["clusterConfigMap"]))
    resources = {}
    try:
        for doc in yaml.safe_load_all(recovery["manifest"]):
            if not doc:
                continue
            meta = doc["metadata"]
            key = (doc["kind"], meta["name"])
            if key in expected and meta.get("namespace", target["namespace"]) == target["namespace"]:
                if key in resources:
                    raise ValueError("Ambiguous release configuration in Helm manifest")
                resources[key] = doc
    except (yaml.YAMLError, KeyError, TypeError, AttributeError):
        # Never include raw YAML or credential-bearing values in a failure message.
        raise ValueError("Unreadable release configuration in Helm manifest") from None
    if resources.keys() != expected:
        raise ValueError("Missing release configuration in Helm manifest")
    for config in ([proxy, values["clusterConfigMap"]] if candidate_check else [proxy]):
        live = command_json([*kubectl, "get", "configmap", config, "-o", "json"])
        if not live.get("data") or live["data"] != resources["ConfigMap", config].get("data"):
            kind = "Web" if config == proxy else "Worker"
            raise ValueError(kind + " configuration differs from the deployed Helm release")
        if candidate_check and (live["metadata"]["namespace"] != target["namespace"]
                                or live["metadata"]["name"] != config or live["metadata"].get("deletionTimestamp")
                                or live.get("binaryData")):
            raise ValueError("Unexpected CPU seed ConfigMap")
    observed = {}
    for component, role in components.items():
        name = release + "-" + component
        spec = resources["Deployment", name]["spec"]
        template = spec["template"]
        annotation = "checksum/web-config" if component == "web" else "checksum/cluster-config"
        checksum = template["metadata"].get("annotations", {}).get(annotation)
        count = values["replicas"][component]
        if (type(count) is not int or count < 0 or spec.get("replicas") != count
                or not isinstance(checksum, str) or not re.fullmatch("[a-f0-9]{64}", checksum)):
            raise ValueError(f"Invalid Helm configuration for {name}")
        configuration = (checksum, proxy if component == "web" else values["clusterConfigMap"], pilot_claim)
        _verify_configuration(template, component, configuration)
        repo = ("sim-platform-build/" if candidate_check else "sim-platform/") + role
        ids = runtime_ids(registry, repo, registry.closure(repo, digests[role]))
        observed[component] = deployed_workload(
            kubectl, "deployment", name, values["images"][role], ids, container=component,
            suspended=bool(target.get("suspended") and component != "web"), expected_replicas=count,
            configuration=configuration, check=partial(candidate_check, spec) if candidate_check else None)
    return observed, recovery


def deployed_workload(kubectl, kind, name, ref, ids, *, container=None, group="containers", suspended=False,
                      expected_replicas=None, allow_preloaded=False, configuration=None, check=None):
    obj = command_json([*kubectl, "get", kind, name, "-o", "json"])
    spec, status = obj["spec"], obj["status"]
    if kind.lower() == "pod":
        selected = {c["name"] for c in spec["containers"] if c["image"] == ref}
        statuses = {c["name"]: c for c in status.get("containerStatuses", [])}
        if (obj["metadata"].get("deletionTimestamp") or not selected or status.get("phase") != "Running"
                or not all(statuses.get(c, {}).get("ready") and observed_digest(statuses[c]) in ids for c in selected)):
            raise ValueError(f"Pod is not ready on the intended digest: {name}")
        return [obj["metadata"]["uid"]]
    replicas = spec.get("replicas", 1)
    if ((expected_replicas is not None and replicas != expected_replicas) or (replicas == 0) != suspended
            or status.get("observedGeneration", 0) < obj["metadata"]["generation"]
            or min(status.get("readyReplicas", 0), status.get("updatedReplicas", 0)) != replicas):
        raise ValueError(f"Rollout incomplete: {name}")
    containers = [c["name"] for c in spec["template"]["spec"].get(group, [])
                  if c["image"] == ref and (container is None or container == c["name"])]
    if not containers:
        raise ValueError(f"{name} does not select the intended digest")
    if container is not None and not allow_preloaded and any(c["name"] in containers and c.get("imagePullPolicy") == "Never"
                                                             for c in spec["template"]["spec"].get(group, [])):
        raise ValueError(f"Registered container cannot pull its released image: {name}/{container}")
    if configuration:
        _verify_configuration(spec["template"], container, configuration)
    labels = ",".join(k + "=" + v for k, v in spec["selector"]["matchLabels"].items())
    listing = command_json([*kubectl, "get", "pods", "-l", labels, "-o", "json"])
    pods = listing["items"]
    allowed_owners = {obj["metadata"]["uid"]}
    if kind.lower() == "deployment":
        replicasets = command_json([*kubectl, "get", "replicasets", "-l", labels, "-o", "json"])
        if check:
            check(obj, listing, replicasets)
        sets = replicasets["items"]
        allowed_owners = {s["metadata"]["uid"] for s in sets if any(
            o["uid"] == obj["metadata"]["uid"] and o.get("controller") for o in s["metadata"].get("ownerReferences", []))}
    ready = []
    for pod in pods:
        if pod["metadata"].get("deletionTimestamp") or not any(
            o["uid"] in allowed_owners and o.get("controller") for o in pod["metadata"].get("ownerReferences", [])
        ):
            continue
        if suspended and pod["status"].get("phase") not in {"Succeeded", "Failed"}:
            raise ValueError(f"Suspended auxiliary workload has a live Pod: {name}")
        if suspended:
            continue
        if configuration:
            _verify_configuration(pod, container, configuration)
        selected = {c["name"]: c for c in pod["spec"].get(group, [])}
        field = "containerStatuses" if group == "containers" else "initContainerStatuses"
        actual = {c["name"]: c for c in pod["status"].get(field, [])}
        def verified(c):
            request, status = selected.get(c, {}), actual.get(c, {})
            healthy = status.get("ready") if group == "containers" or request.get("restartPolicy") == "Always" else (
                status.get("state", {}).get("terminated", {}).get("exitCode") == 0)
            return request.get("image") == ref and healthy and observed_digest(status) in ids
        if all(verified(c) for c in containers):
            ready.append(pod["metadata"]["uid"])
    if len(ready) != replicas:
        raise ValueError(f"Ready Pods have not read back the proposed digest: {name}")
    return sorted(ready)


def auxiliary_site(site, target):
    client = list(site["consumers"][target["cluster"]])
    if client[:2] == ["docker", "exec"] and "-i" not in client[2:4]:
        client.insert(2, "-i")
    return {**site, "kubectl": client, "namespace": target["namespace"], "release": target["release"]}


def _check_discard_suspension(site, target):
    """A pending rollout may preclude a full release readback. Check the two stopped workloads directly."""
    version, live = release_helm.read(target)
    auxiliary_models(site, target, live, live)
    kubectl = [*site["consumers"][target["cluster"]], "-n", target["namespace"]]
    for component in ("api", "orchestrator"):
        deployed_workload(kubectl, "deployment", target["release"] + "-" + component,
                          live["images"]["control"], (), container=component, suspended=True)
    if release_helm.read(target)[0] != version:
        raise ValueError(f"Auxiliary Helm release changed during suspension check: {target['release']}")


def frozen_task_holds(site, catalog, observed, legacy=None):
    """Check enrolled APIs before either cleanup, including queues without a Pod."""
    if observed is not None:
        legacy = observed["legacyBindings"]
    targets = {"primary": site}
    for key, target in release_helm.targets(site).items():
        if target.get("suspended"):
            # There is no API to query. Only an observed suspension and the
            # operator-maintained offline pins already read by site_holds suffice.
            if (not site.get("retainedImagesFile") or observed is not None
                    and observed["auxiliaryHelm"].get(key, {}).get("models") != {"suspended": True}):
                raise ValueError(f"Verify suspension and register offline task pins in retainedImagesFile for {key}")
            if observed is None:
                _check_discard_suspension(site, target)
            continue
        targets[key] = auxiliary_site(site, target)

    authorities = {}
    for prefix, cfg in (("sim-platform", site["formal"]), ("sim-platform-build", site["candidate"])):
        authorities[prefix] = {cfg["pull"], urlsplit(cfg["url"]).netloc, cfg.get("dockerPull")}
    aliases = {row["legacy"]: row["canonical"] for row in legacy.values()}
    script = Path(__file__).with_name("check_release_task_images.py").read_text()
    holds = set()
    for key, target in targets.items():
        try:
            data = subprocess.check_output([
                *target["kubectl"], "-n", target["namespace"], "exec", "deployment/" + target["release"] + "-api",
                "--", "python", "-B", "-c", script,
            ], stderr=subprocess.PIPE, timeout=60)
            refs = json.loads(data)
            if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
                raise ValueError
            for ref in refs:
                if key == "primary" and ref in aliases:
                    # Enrollment also protects the formal copy. It cannot rewrite an already queued pull.
                    host, _, relative = ref.partition("/")
                    if host in authorities["sim-platform-build"] and relative.startswith("sim-platform-build/"):
                        holds.add(split_ref(relative))
                    ref = aliases[ref]
                host, _, relative = ref.partition("/")
                repo, digest = split_ref(relative)
                prefix, _, role = repo.partition("/")
                if not host or host not in authorities.get(prefix, ()) or role not in catalog:
                    raise ValueError
                holds.add((repo, digest))
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ValueError(f"Unable to verify frozen task images for {key}") from None
    return holds


def auxiliary_models(site, target, selection, live):
    aux = auxiliary_site(site, target)
    cm = command_json([*aux["kubectl"], "-n", aux["namespace"], "get", "configmap", live["clusterConfigMap"], "-o", "json"])
    config = json.loads(cm["data"]["cluster.json"])
    if config != live["clusterConfiguration"]:
        raise ValueError(f"Auxiliary mounted configuration differs from Helm: {target['release']}")
    if target.get("suspended"):
        if (live["replicas"]["api"] or live["replicas"]["orchestrator"]
                or selection["clusterConfiguration"].get("release_model_qualifications")
                or any(p.get("model_artifact") for p in selection["clusterConfiguration"]["profiles"])):
            raise ValueError("Suspended model service requires its own active qualification check")
        return {"suspended": True}, cm["metadata"]["uid"]
    return verify_models(aux, selection, config), cm["metadata"]["uid"]


def check_auxiliary_models(site, selections):
    registered = release_helm.targets(site)
    for key, selection in selections.items():
        target = registered[key]
        _, live = release_helm.read(target)
        auxiliary_models(site, target, selection, live)


def auxiliary_readback(site, registry, selections):
    result = {}
    registered = release_helm.targets(site)
    for key, selection in selections.items():
        target = registered[key]
        version, live = release_helm.read(target)
        if ({field: live[field] for field in release_helm.FIELDS} != selection
                or live.get("releaseImageBindings") != image_bindings(selection)):
            raise ValueError(f"Auxiliary Helm release differs from the proposed worker configuration: {key}")
        models, uid = auxiliary_models(site, target, selection, live)
        kubectl = [*site["consumers"][target["cluster"]], "-n", target["namespace"]]
        digests = {role: split_ref(ref.split("/", 1)[1])[1] for role, ref in selection["images"].items()}
        pods, _ = _chart_workloads(target, version, live, kubectl, registry, digests)
        if release_helm.read(target)[0] != version:
            raise ValueError(f"Auxiliary Helm release changed during readback: {key}")
        result[key] = {"revision": version, "settings": release_helm.settings(live),
                       "configMapUID": uid, "models": models, "readyPods": pods}
    return result

def observed_settings(observed):
    """Old manual observations may cover just the image bindings."""
    keys = ("helmValuesSha256", "deliveryValuesSha256")
    pins = [observed[k] for k in keys if k in observed]
    if any(not isinstance(p, str) or not re.fullmatch("[a-f0-9]{64}", p) or p != pins[0] for p in pins):
        raise ValueError("Invalid or conflicting Helm settings fingerprints")
    return pins[0] if pins else None


def settings_digest(values, *expected):
    if __package__:
        from .plan_image_release import fingerprint
    else:
        from plan_image_release import fingerprint
    digest = fingerprint(values)
    if any(pin is not None and pin != digest for pin in expected):
        raise ValueError("Helm settings differ from the recorded site values")
    return digest


def model_baseline(previous, fingerprint):
    """Keep the outgoing profiles available when the API already mounts the new ones."""
    settings_digest(previous, fingerprint)
    before = previous.get("clusterConfiguration")
    if not isinstance(before, dict) or not before:
        raise ValueError("Missing worker configuration in the previous Helm revision")
    return before


def controller_claim(values):
    """An omitted claim and the Chart's empty default both use temporary storage."""
    claim = values.get("controllerDataClaim", "")
    if not isinstance(claim, str) or claim and not LABEL.fullmatch(claim):
        raise ValueError("Invalid CPU pilot controller PVC")
    return claim


def check_controller_claim(expected, *values):
    if any(controller_claim(settings) != expected for settings in values):
        raise ValueError("The first formal release must retain the CPU seed's controller PVC")


def live_readback(site, state, registry, legacy=None, *, require_bindings=False, values_fingerprint=None,
                  baseline_fingerprint=None, cpu_settings=None, rollback_baseline=None):
    release = site["release"]
    helm = [*site["helm"], "-n", site["namespace"]]
    kubectl = [*site["kubectl"], "-n", site["namespace"]]
    def status():
        result = command_json([*helm, "status", release, "-o", "json"])
        if result["info"]["status"] != "deployed" or "r" + str(result["version"]) != state["current"]["revision"]:
            raise ValueError("The deployed Helm revision differs from the proposed release")
    status()
    values = command_json([*helm, "get", "values", release, "--all", "-o", "json"])
    settings = settings_digest(values, values_fingerprint)
    claim = None
    if cpu_settings is not None:
        # The initial --values file omits chart defaults. Compare the exact submitted
        # overrides to that revision and bind the effective worker configuration too.
        version = state["current"]["revision"][1:]
        supplied = command_json([*helm, "get", "values", release, "--revision", version, "-o", "json"])
        submitted_pin, config_pin, claim = cpu_settings
        settings_digest(supplied, submitted_pin)
        settings_digest(values["clusterConfiguration"], config_pin)
        check_controller_claim(claim, supplied, values)
    if not require_bindings:
        site = site_for_revision(site, values)
    remaining = check_values(site, state, values, legacy)
    auxiliary = (release_helm.selected(site, values) if require_bindings or "releaseHelmValues" in values else {})
    if require_bindings and site.get("releaseWorkloads"):
        release_workloads.selected(site, state, values)
    if (require_bindings or values.get("releaseImageBindings")) and values.get("releaseImageBindings") != image_bindings(values):
        raise ValueError("Helm has not registered the complete verified image bindings")
    cm = command_json([*kubectl, "get", "configmap", values["clusterConfigMap"], "-o", "json"])
    if json.loads(cm["data"]["cluster.json"]) != values["clusterConfiguration"]:
        raise ValueError("Live worker configuration differs from the deployed Helm release")
    roles = records(state)
    for key, row in state["current"]["images"].items():
        repo = "sim-platform/" + key.partition("/")[0]
        if registry.manifest(repo, row["tag"])[0] != roles[key]:
            raise ValueError(f"Formal image is unavailable: {key}")
    version = int(state["current"]["revision"][1:])
    observed, recovery = _chart_workloads(site, version, values, kubectl, registry, roles, claim)
    for role, target in site.get("externalWorkloads", {}).items():
        if role in roles:
            repo = "sim-platform/" + role
            ref = pin(site["formal"]["pull"], role, roles[role])
            ids = runtime_ids(registry, repo, registry.closure(repo, roles[role]))
            observed[role] = deployed_workload([*site["kubectl"], "-n", target["namespace"]], target["kind"],
                                               target["name"], ref, ids)
    targets = release_workloads.targets(site)
    external = values.get("releaseWorkloadImages", {})
    policies = {}
    if external and not require_bindings and site.get("stateDirectory"):
        snapshot = Path(site["stateDirectory"]) / ("workloads-" + state["current"]["revision"] + ".json")
        if snapshot.exists():
            policies = json.loads(snapshot.read_bytes())
    for key, ref in external.items():
        target = targets[key]
        role = target["role"]
        repo = "sim-platform/" + role
        ids = runtime_ids(registry, repo, registry.closure(repo, roles[role]))
        if target["kind"] == "ComposeService":
            observed[key] = [release_compose.current(site, target, expected=ref, ids=ids)[1]]
            continue
        client = [*site["consumers"][target["cluster"]], "-n", target["namespace"]]
        saved = policies.get(key)
        preloaded = not require_bindings and (saved == ref or isinstance(saved, dict) and
                                               saved.get("image") == ref and saved.get("pullPolicy") == "Never")
        observed[key] = deployed_workload(client, target["kind"], target["name"], ref, ids,
                                          container=target["container"], group=target["group"], suspended=target.get("suspended", False),
                                          allow_preloaded=preloaded)
    before = rollback_baseline
    if require_bindings and state.get("rollback"):
        # After Helm upgrades the API, its mounted config is already the target. A
        # registration made since prepare can still depend on the previous profile.
        revision = state["rollback"]["revision"]
        previous = command_json([*helm, "get", "values", release, "--revision", revision[1:], "--all", "-o", "json"])
        before = model_baseline(previous, baseline_fingerprint)
    elif baseline_fingerprint:
        raise ValueError("Missing previous Helm revision for this site delivery")
    models = verify_models(site, values, before)
    auxiliary_observed = auxiliary_readback(site, registry, auxiliary)
    revision = state["current"]["revision"]
    result = {"protectedModels": models["protectedModels"], "revision": revision,
              "imageBindingsDigest": bindings_digest(revision, image_overlay(values)), "helmValuesSha256": settings,
              "readyPods": observed, "configMapUID": cm["metadata"]["uid"],
              "legacyBindings": remaining, "auxiliaryHelm": auxiliary_observed}
    if site.get("bootstrapPrimary") is True:
        result["primaryHelm"] = release_helm.describe(version, values)
        result["primaryHelm"]["recovery"] = recovery
    status()
    return result
