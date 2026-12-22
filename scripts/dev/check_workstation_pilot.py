"""Compare a five-Pod CPU pilot render to its pinned values and standalone data manifest. No live calls."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from local_platform.cluster_execution.models import dns_label
from scripts.dev import build_staged_image as inputs, image_promotion, release_inventory
from scripts.dev.plan_cpu_checks import pilot_worker
from scripts.dev.plan_workstation_storage import ROLES, workspace

KUBE = Path(__file__).resolve().parents[2] / "config/kubernetes"
DATA = {"postgresql": ("postgres", 5432, "db"), "seaweedfs": ("s3", 8333, "data")}
ATTEMPT = "execution.sim-platform.io/attempt"


class PilotMismatch(ValueError):
    """Only locally defined check names may be reported to the CLI."""


def _expect(condition, check):
    if not condition:
        raise PilotMismatch(f"Unexpected CPU pilot {check}")


class _Manifest(yaml.SafeLoader):
    """Accept the JSON-compatible subset emitted by the pilot chart and data templates."""

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        _expect(len(result) == len(node.value) and all(isinstance(k, str) for k in result), "mapping keys")
        return result


def _documents(path, checksum):
    raw = inputs._read(path)
    _expect(sha256(raw).hexdigest() == checksum, "manifest digest")
    return [d for d in yaml.load_all(raw, Loader=_Manifest) if d is not None]


def _index(rows, key):
    result = {row[key]: row for row in rows}
    _expect(len(result) == len(rows), "duplicate names")
    return result


def _inventory(rows, default):
    result = {}
    for doc in rows:
        meta, kind = doc["metadata"], doc["kind"]
        _expect(kind not in {"Secret", "Ingress", "Job", "CronJob", "DaemonSet", "ReplicaSet", "Pod", "List"},
                "extra resources")
        name = meta["name"]
        ns = meta.get("namespace", default)
        key = kind, ns, name
        _expect(key not in result and ns, "namespace or duplicate resource")
        result[key] = doc
    return result


def _image(ref):
    registry, repository = ref.split("/", 1)
    parsed = urlsplit("//" + registry)
    _expect(parsed.hostname and parsed.username is None and not parsed.query and not parsed.fragment
            and not parsed.hostname.rstrip(".").endswith(".invalid") and parsed.hostname != "invalid"
            and (parsed.port is None or parsed.port > 0), "registry address")
    return release_inventory.split_ref(repository)


def _select(selector, labels):
    _expect(selector.keys() <= {"matchLabels", "matchExpressions"}, "label selector")
    if not selector.get("matchLabels", {}).items() <= labels.items():
        return False
    for rule in selector.get("matchExpressions", []):
        op, key = rule["operator"], rule["key"]
        _expect(op in {"In", "Exists"}, "selector operator")
        if key not in labels or (op == "In" and labels[key] not in rule["values"]):
            return False
    return True


def _route(policy, direction, source, target, port):
    local, peer, field = (source, target, "to") if direction == "egress" else (target, source, "from")
    ns, labels = peer
    _expect(_select(policy["podSelector"], local[1]) and direction.title() in policy["policyTypes"],
            "policy selection")
    for rule in policy[direction]:
        if not any(p.get("protocol", "TCP") == "TCP" and p.get("port") == port for p in rule.get("ports", [])):
            continue
        for endpoint in rule.get(field, []):
            if "podSelector" not in endpoint or not _select(endpoint["podSelector"], labels):
                continue
            if "namespaceSelector" in endpoint:
                if _select(endpoint["namespaceSelector"], {"kubernetes.io/metadata.name": ns}):
                    return
            elif local[0] == ns:
                return
    raise PilotMismatch(f"Missing CPU pilot {direction} route on TCP port {port}")


def _service(resources, namespace, name, template, port, target, number, *, headless=False):
    svc = resources["Service", namespace, name]["spec"]
    endpoint, = svc["ports"]
    selector = svc["selector"]
    selected = [obj["spec"]["template"] for (kind, ns, _), obj in resources.items()
                if kind in {"StatefulSet", "Deployment"} and ns == namespace
                and selector.items() <= obj["spec"]["template"]["metadata"]["labels"].items()]
    container, = template["spec"]["containers"]
    _expect(svc.get("type", "ClusterIP") == "ClusterIP" and (svc.get("clusterIP") == "None") == headless
            and selector and len(selected) == 1 and selected[0] is template
            and endpoint["port"] == port and endpoint.get("protocol", "TCP") == "TCP"
            and endpoint["targetPort"] == target
            and [(p["containerPort"], p.get("protocol", "TCP")) for p in container["ports"]
                 if p["name"] == target] == [(number, "TCP")], f"service on TCP port {port}")


def _files(pod, container):
    volumes = _index(pod["volumes"], "name")
    mounts = _index(container["volumeMounts"], "name")
    _expect(mounts.keys() <= volumes.keys(), "unbound volume")
    for name, volume in volumes.items():
        if "persistentVolumeClaim" in volume:
            _expect(not volume["persistentVolumeClaim"].get("readOnly") and name in mounts
                    and not mounts[name].get("readOnly"), "writable pilot claim")
    claims = {name: v["persistentVolumeClaim"]["claimName"] for name, v in volumes.items()
              if "persistentVolumeClaim" in v}
    return volumes, mounts, claims


def _control_process(role, container, env, volumes, mounts):
    controller = role == "orchestrator"
    command = (["python", "-m", "local_platform.app.orchestrator"] if controller else
               ["python", "-m", "uvicorn", "local_platform.app.split_api:create_api", "--factory",
                "--host", "0.0.0.0", "--port", "8080"])
    _expect(container["command"] == command and not container.get("args") and not container.get("envFrom")
            and env["SIM_PLATFORM_EXECUTION_BACKEND"] == "kubernetes"
            and env["SIM_PLATFORM_DOMAIN_BACKEND"] == "postgresql", role + " startup")
    _expect(env["SIM_PLATFORM_CLUSTER_CONFIG"] == "/etc/sim-platform/cluster.json"
            and set(volumes["config"]["configMap"]) == {"name"}
            and mounts["config"] == {"name": "config", "mountPath": "/etc/sim-platform", "readOnly": True},
            role + " cluster configuration")
    root = "/var/lib/sim-platform" if controller else "/state/platform"
    if controller:
        _expect(mounts["controller-data"].get("subPath") == "platform"
                and not mounts["controller-data"].get("subPathExpr")
                and mounts["controller-data"]["mountPath"] == root, "controller data mount")
    else:
        _expect(mounts["state"]["mountPath"] == "/state" and not mounts["state"].get("readOnly")
                and "emptyDir" in volumes["state"], "API scratch space")
    # A nested scratch mount can silently redirect a subset of controller writes.
    _expect(env["SIM_PLATFORM_DATA"] == root and not any(
        m["mountPath"].startswith(root + "/") or (m["mountPath"] == root and k != "controller-data")
        or m["mountPath"].startswith("/etc/sim-platform/") for k, m in mounts.items()), role + " data path")


def _controls(app, values, endpoints, namespace, release):
    config = values["clusterConfiguration"]
    worker = pilot_worker(config)
    _expect(config["artifact_backend"] == "s3" and config["namespace"] == values["workloadNamespace"]
            and worker.service_account == values["workerServiceAccount"], "worker location")
    _expect(not worker.resources.gpu_count and config["callback_ca_config_map"]
            and values["releaseImageBindings"] == image_promotion.image_bindings(values), "worker bindings or CA")
    _expect(_image(worker.image)[0].rsplit("/", 1)[-1] == "worker-data", "worker-data image")
    callback = f"{release}-callbacks.{namespace}.svc"
    _expect(config["callback_url"] == f"https://{callback}/internal/v1"
            and callback in values["allowedHosts"].split(","), "callback address")
    endpoints["worker"] = (config["namespace"], {**config["labels"], ATTEMPT: "allocation"})
    _expect(("ServiceAccount", config["namespace"], values["workerServiceAccount"]) in app, "worker account")
    secrets = {"database": set(), "objects": set()}
    for role in ROLES:
        name = release + "-" + role
        spec = app["Deployment", namespace, name]["spec"]
        template = spec["template"]
        pod = template["spec"]
        container, = pod["containers"]
        labels = template["metadata"]["labels"]
        endpoints[role] = namespace, labels
        _expect(type(spec["replicas"]) is int and spec["replicas"] == values["replicas"][role] == 1
                and _select(spec["selector"], labels)
                and container["image"] == values["images"]["web" if role == "web" else "control"]
                and container["resources"] == values["resources"][role], role + " reservation or image")
        _image(container["image"])
        for key, path in (("liveness", "/livez"), ("readiness", "/readyz"), ("startup", "/livez")):
            request = container[key + "Probe"]["httpGet"]
            _expect(request["port"] == "http" and request["path"] == ("/" if role == "web" else path)
                    and any(p["name"] == "http" and p["containerPort"] == 8080 for p in container["ports"]),
                    role + " " + key + " probe")
        volumes, mounts, claims = _files(pod, container)
        required = {"controller-data": values["controllerDataClaim"]} if role == "orchestrator" else {}
        _expect(claims == required, role + " persistent storage")
        if role != "orchestrator":
            _service(app, namespace, name, template, 80, "http", 8080)
        if role == "web":
            _service(app, namespace, release + "-callbacks", template, 443, "callbacks", 8443)
            tls = volumes["callbacks"]["secret"]["secretName"]
            proxy = app["ConfigMap", namespace, volumes["proxy"]["configMap"]["name"]]["data"]
            _expect(tls and tls == values["callbackTLS"]["secretName"]
                    and mounts["callbacks"]["mountPath"] == "/run/sim-callback-tls"
                    and "listen 8443 ssl;" in proxy["callbacks.server"]
                    and all(f"proxy_pass http://{release}-api.{namespace}.svc;" in proxy[key]
                            for key in ("api.location", "callbacks.server")), "web proxy or callback TLS")
            continue
        env = {k: v.get("value") for k, v in _index(container["env"], "name").items()}
        _control_process(role, container, env, volumes, mounts)
        actual = app["ConfigMap", namespace, volumes["config"]["configMap"]["name"]]["data"]["cluster.json"]
        _expect(json.loads(actual, object_pairs_hook=inputs._unique) == config
                and volumes["object-ca"]["configMap"]["name"] == values["objectCAConfigMap"]
                and {"key": "ca.crt", "path": "ca.crt"} in volumes["object-ca"]["configMap"]["items"]
                and values["objectCAConfigMap"] and env["AWS_CA_BUNDLE"] == "/run/sim-object-ca/ca.crt"
                and mounts["object-ca"]["mountPath"] == "/run/sim-object-ca", "cluster config or object CA")
        for volume, key, file in (("database", "DATABASE", "connection"), ("objects", "ARTIFACT", "storage.json")):
            secret = volumes[volume]["secret"]["secretName"]
            _expect(secret and mounts[volume]["readOnly"] is True and
                    env[f"SIM_PLATFORM_{key}_CREDENTIAL_FILE"] == mounts[volume]["mountPath"] + "/" + file,
                    "credential file projection")
            secrets[volume].add(secret)
        if role == "api":
            _expect(env["SIM_PLATFORM_ALLOWED_HOSTS"] == values["allowedHosts"], "allowed callback host")
        else:
            _expect(env["SIM_PLATFORM_WORKER_OBJECT_CA_CONFIG_MAP"] == values["objectCAConfigMap"]
                    and volumes["signing"]["secret"]["secretName"]
                    and env["SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE"] == mounts["signing"]["mountPath"] + "/key",
                    "orchestrator files")
    _expect(all(len(refs) == 2 for refs in secrets.values()), "separate API and controller credential references")
    return worker.sha256


def _secret_files(volumes, sources, keys):
    for key in keys:
        secret = volumes[key]["secret"]
        _expect(secret == dict(sources[key]["secret"], secretName=dns_label(secret["secretName"])),
                "data service file projection")


def _postgres(data, namespace, server, files, example, hba, bootstrap):
    volumes, mounts, _ = files
    expected, = example["containers"]
    sources, expected_mounts, _ = _files(example, expected)
    env = _index(expected["env"], "name")
    if not bootstrap:
        del sources["bootstrap"], expected_mounts["bootstrap"]
        del env["POSTGRES_PASSWORD_FILE"], env["POSTGRES_INITDB_ARGS"]
    _expect(volumes.keys() == sources.keys() and mounts == expected_mounts
            and not server.get("envFrom") and _index(server["env"], "name") == env,
            "PostgreSQL bootstrap phase")
    _expect(not server.get("command") and server["args"] == expected["args"], "PostgreSQL options")
    projections = ("tls", "bootstrap") if bootstrap else ("tls",)
    _secret_files(volumes, sources, projections)
    config = volumes["hba"]["configMap"]
    rules = data["ConfigMap", namespace, config["name"]]
    _expect(set(config) == {"name"} and rules.get("immutable") is True and rules["data"] == hba["data"],
            "PostgreSQL authentication rules")


def _servers(data, endpoints, namespace, replicas, bootstrap):
    claims = set()
    docs = list(yaml.safe_load_all((KUBE / "workstation-data.example.yaml").read_text()))
    examples = {d["metadata"]["name"]: d for d in docs if d["kind"] == "StatefulSet"}
    hba, = (d for d in docs if d["kind"] == "ConfigMap")
    for name, (target, port, volume) in DATA.items():
        server = data["StatefulSet", namespace, name]
        spec = server["spec"]
        template = spec["template"]
        pod = template["spec"]
        container, = pod["containers"]
        labels = template["metadata"]["labels"]
        endpoints[name] = namespace, labels
        _expect(type(spec["replicas"]) is int and spec["replicas"] == replicas
                and spec["updateStrategy"]["type"] == "OnDelete" and _select(spec["selector"], labels)
                and container["readinessProbe"]["tcpSocket"]["port"] == target, name + " lifecycle")
        baseline = examples[name]
        ref = baseline["spec"]["template"]["spec"]["containers"][0]["image"].split("/", 1)[1]
        _expect(_image(container["image"])[1] == release_inventory.split_ref(ref)[1]
                and server["metadata"]["annotations"]["execution.sim-platform.io/upstream-index"]
                == baseline["metadata"]["annotations"]["execution.sim-platform.io/upstream-index"], name + " image")
        _service(data, namespace, name, template, port, target, port)
        _service(data, namespace, spec["serviceName"], template, port, target, port, headless=True)
        files = _files(pod, container)
        volumes, mounts, persistent = files
        example = baseline["spec"]["template"]["spec"]
        _expect(set(persistent) == {volume}, name + " storage")
        if name == "postgresql":
            _postgres(data, namespace, container, files, example, hba, bootstrap)
        else:
            expected, = example["containers"]
            sources, expected_mounts, _ = _files(example, expected)
            _expect(not container.get("command") and container["args"] == expected["args"]
                    and not container.get("env") and not container.get("envFrom")
                    and sources.keys() == volumes.keys() and mounts == expected_mounts,
                    "SeaweedFS options or mounts")
            _secret_files(volumes, sources, ("tls", "identities"))
        claims.add(dns_label(persistent[volume]))
    _expect(len(claims) == 2, "shared database and object PVC")


def inspect(values, rendered, servers, *, phase, release="sim-local", namespace="sim-local-system"):
    """Check intended routes for the standalone pilot. This is not a general NetworkPolicy evaluator."""
    dns_label(release)
    dns_label(namespace)
    workspace(values)
    replicas = {"prepare": 0, "initialize": 1, "running": 1}[phase]
    bootstrap = phase != "running"
    app = _inventory(rendered, namespace)
    data = _inventory(servers, None)
    data_ns, = {ns for _, ns, _ in data}
    _expect(len({namespace, data_ns, values["workloadNamespace"]}) == 3, "namespace separation")
    _expect(sum(k in {"StatefulSet", "Deployment"} for k, _, _ in app) == 3
            and sum(k in {"StatefulSet", "Deployment"} for k, _, _ in data) == 2, "workload count")
    endpoints = {}
    profile = _controls(app, values, endpoints, namespace, release)
    _servers(data, endpoints, data_ns, replicas, bootstrap)
    policies = {}
    for name, (ns, _) in endpoints.items():
        owner, key = (data, name) if name in DATA else (app, release + "-" + name)
        policies[name] = owner["NetworkPolicy", ns, key]["spec"]
    routes = (("worker", "web", 8443), ("web", "api", 8080), ("orchestrator", "worker", 8081),
              ("worker", "seaweedfs", 8333), ("api", "seaweedfs", 8333), ("orchestrator", "seaweedfs", 8333),
              ("api", "postgresql", 5432), ("orchestrator", "postgresql", 5432))
    for src, dst, port in routes:
        _route(policies[src], "egress", endpoints[src], endpoints[dst], port)
        _route(policies[dst], "ingress", endpoints[src], endpoints[dst], port)
    return dict(schema="sim-platform-cpu-pilot-render.v1", phase=phase, desired_replicas=3 + 2 * replicas,
                intended_routes=len(routes), worker_profile_sha256=profile, data_replicas_each=replicas,
                postgres_bootstrap=bootstrap, referenced_credentials_opened=False, site_verified=False, deployed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("values", "rendered", "data"):
        parser.add_argument("--" + key, required=True, nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--phase", required=True, choices=("prepare", "initialize", "running"))
    parser.add_argument("--release", default="sim-local")
    parser.add_argument("--namespace", default="sim-local-system")
    args = parser.parse_args(argv)
    try:
        result = inspect(inputs.pinned(*args.values), _documents(*args.rendered), _documents(*args.data),
                         phase=args.phase, release=args.release, namespace=args.namespace)
    except PilotMismatch as exc:
        parser.error(str(exc))
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, OSError, RecursionError, yaml.YAMLError):
        # Avoid repeating credentials or arbitrary content from malformed documents.
        parser.error("Check pilot file pins, workload identities, images, mounts, services and peer policies")
    result["input_sha256"] = {key: getattr(args, key)[1] for key in ("values", "rendered", "data")}
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
