"""Compare release pins with Helm values, running workloads and registered model identities."""

import json
from pathlib import Path
import re
import subprocess

if __package__:
    from .release_registry import split_ref
    from . import release_workloads
else:
    from release_registry import split_ref
    import release_workloads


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

def check_values(site, state, values, legacy=None):
    digests = records(state)
    pins = {key: pin(site["formal"]["pull"], key, digest) for key, digest in digests.items()}
    canonical = set(pins.values())
    external = {pins[k] for k in site.get("externalWorkloads", {}) if k in pins}
    if "releaseWorkloadImages" in values:
        external.update(release_workloads.selected(site, state, values).values())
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

def deployed_workload(kubectl, kind, name, ref, ids, *, container=None, group="containers"):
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
    if (replicas < 1 or status.get("observedGeneration", 0) < obj["metadata"]["generation"]
            or min(status.get("readyReplicas", 0), status.get("updatedReplicas", 0)) != replicas):
        raise ValueError(f"Rollout incomplete: {name}")
    containers = [c["name"] for c in spec["template"]["spec"].get(group, [])
                  if c["image"] == ref and (container is None or container == c["name"])]
    if not containers:
        raise ValueError(f"{name} does not select the intended digest")
    labels = ",".join(k + "=" + v for k, v in spec["selector"]["matchLabels"].items())
    pods = command_json([*kubectl, "get", "pods", "-l", labels, "-o", "json"])["items"]
    allowed_owners = {obj["metadata"]["uid"]}
    if kind.lower() == "deployment":
        sets = command_json([*kubectl, "get", "replicasets", "-l", labels, "-o", "json"])["items"]
        allowed_owners = {s["metadata"]["uid"] for s in sets if any(
            o["uid"] == obj["metadata"]["uid"] and o.get("controller") for o in s["metadata"].get("ownerReferences", []))}
    ready = []
    for pod in pods:
        if pod["metadata"].get("deletionTimestamp") or not any(
            o["uid"] in allowed_owners and o.get("controller") for o in pod["metadata"].get("ownerReferences", [])
        ):
            continue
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

def live_readback(site, state, registry, legacy=None, *, require_bindings=False):
    release = site["release"]
    helm = [*site["helm"], "-n", site["namespace"]]
    kubectl = [*site["kubectl"], "-n", site["namespace"]]
    def status():
        result = command_json([*helm, "status", release, "-o", "json"])
        if result["info"]["status"] != "deployed" or "r" + str(result["version"]) != state["current"]["revision"]:
            raise ValueError("The deployed Helm revision differs from the proposed release")
    status()
    values = command_json([*helm, "get", "values", release, "--all", "-o", "json"])
    remaining = check_values(site, state, values, legacy)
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
    observed = {}
    for name, role in [("api", "control"), ("orchestrator", "control"), ("web", "web")]:
        repo = "sim-platform/" + role
        ref = values["images"][role]
        ids = runtime_ids(registry, repo, registry.closure(repo, roles[role]))
        observed[name] = deployed_workload(kubectl, "deployment", release + "-" + name, ref, ids)
    for role, target in site.get("externalWorkloads", {}).items():
        if role in roles:
            repo = "sim-platform/" + role
            ref = pin(site["formal"]["pull"], role, roles[role])
            ids = runtime_ids(registry, repo, registry.closure(repo, roles[role]))
            observed[role] = deployed_workload([*site["kubectl"], "-n", target["namespace"]], target["kind"],
                                               target["name"], ref, ids)
    targets = release_workloads.targets(site)
    for key, ref in values.get("releaseWorkloadImages", {}).items():
        target = targets[key]
        role = target["role"]
        repo = "sim-platform/" + role
        ids = runtime_ids(registry, repo, registry.closure(repo, roles[role]))
        client = [*site["consumers"][target["cluster"]], "-n", target["namespace"]]
        observed[key] = deployed_workload(client, target["kind"], target["name"], ref, ids,
                                          container=target["container"], group=target["group"])
    models = verify_models(site, values)
    status()
    return {"protectedModels": models["protectedModels"], "revision": state["current"]["revision"], "readyPods": observed, "configMapUID": cm["metadata"]["uid"],
            "legacyBindings": remaining}
