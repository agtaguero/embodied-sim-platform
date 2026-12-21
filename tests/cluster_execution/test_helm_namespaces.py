"""Check Helm's actual job authority and network peers in both deployment layouts."""

import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import yaml

from local_platform.cluster_execution.configuration import ClusterConfiguration
from scripts.dev.configure_cluster_pools import capacity_plan, sizing_profiles


CHART = Path(__file__).resolve().parents[2] / "config/kubernetes/chart"
CONTROL = "sim-control"
RELEASE = "platform"
CALLBACK = f"{RELEASE}-callbacks.{CONTROL}.svc"


def cpu_values(worker_namespace, configuration_namespace):
    peer = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "infra"}}}
    return {
        "images": {"control": "example.invalid/control@sha256:" + "a" * 64,
                   "web": "example.invalid/web@sha256:" + "b" * 64},
        "replicas": {"web": 1, "api": 1, "orchestrator": 1},
        "allowedHosts": f"platform-api,{CALLBACK},trial.localhost",
        "workloadNamespace": worker_namespace,
        "workerServiceAccount": "worker",
        "workerQuota": {"priorityClasses": ["batch"], "hard": {"pods": "1", "requests.cpu": "2",
                                                              "requests.memory": "2Gi"}},
        "namespaceQuota": {"pods": "1", "requests.ephemeral-storage": "3Gi", "requests.nvidia.com/gpu": "0",
                           "requests.nvidia.com/gpu.shared": "0"},
        "callbackTLS": {"secretName": "internal-tls"},
        "objectCAConfigMap": "object-ca-v1",
        "networkPolicy": {"enabled": True, "objectPeers": [peer], "objectPort": 8333,
                          "databasePeers": [peer], "kubernetesPeers": [peer]},
        "clusterConfiguration": {
            "schema": "sim-platform-cluster.v1", "artifact_backend": "s3", "namespace": configuration_namespace,
            "volumes": [], "dispatch_workers": 1, "labels": {"app.kubernetes.io/instance": RELEASE},
            "routes": {"dataset_import": "cpu", "dataset_download": "cpu", "dataset_inspection": "cpu",
                       "dataset_preview": "cpu"},
            "profiles": [{
                "schema": "sim-platform-profile.v2", "id": "cpu", "service_account": "worker",
                "image": "example.invalid/worker-data@sha256:" + "c" * 64,
                "handlers": ["cli.dataset_transfer", "dataset.import_inspected", "dataset.inspect", "dataset.preview"],
                "resources": {"cpu_slots": 2, "memory_mib": 2048, "gpu_memory_mib": 0, "ephemeral_storage_mib": 3072},
                "topology": "single-worker", "placement": {"priorityClassName": "batch"},
                "identity": {"run_as_user": 1000, "run_as_group": 1000, "fs_group": 1000},
                "budgets": {"queue_wait_seconds": 300, "startup_seconds": 300, "wall_seconds": 600,
                            "termination_seconds": 30, "finalize_seconds": 60},
            }],
            "callback_url": f"https://{CALLBACK}/internal/v1", "callback_ca_config_map": "callback-ca-v1",
        },
    }


def render(tmp_path, worker_namespace, configuration_namespace, **overrides):
    helm = shutil.which("helm")
    if helm is None:
        pytest.skip("Rendering Kubernetes deployment resources requires Helm")
    values = cpu_values(worker_namespace, configuration_namespace)
    values.update(overrides)
    path = tmp_path / "values.json"
    path.write_text(json.dumps(values))
    return subprocess.run([helm, "template", RELEASE, str(CHART), "-n", CONTROL, "-f", str(path)],
                          text=True, capture_output=True, check=False)


def test_cpu_site_sizes_and_renders_a_data_job_without_helm(tmp_path, monkeypatch):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.cluster_execution.executor import ClusterExecutor
    from local_platform.cluster_execution.service import ClusterService
    from local_platform.generation_control.service import GenerationService

    values = cpu_values("sim-workers", "sim-workers")
    profiles, check = sizing_profiles(values, offline=True)
    assert check == "cluster-configuration"
    node = {"metadata": {"name": "fixture", "uid": "node-uid"},
            "status": {"conditions": [{"type": "Ready", "status": "True"}],
                       "allocatable": {"cpu": "8", "memory": "8Gi", "ephemeral-storage": "16Gi", "pods": "8"}}}
    assert capacity_plan([node], profiles, 0, 0, values=values)["active_capacity"] == {"cpu": 1, "gpu": 0}
    reduced = {**values, "namespaceQuota": {**values["namespaceQuota"], "requests.ephemeral-storage": "3071Mi"}}
    assert capacity_plan([node], profiles, 0, 0, values=reduced)["active_capacity"]["cpu"] == 0

    config = ClusterConfiguration.from_dict(values["clusterConfiguration"])
    monkeypatch.setattr("local_platform.cluster_execution.artifact_store.api.configured_artifacts", lambda _: object())
    store = SimpleNamespace(manifest=lambda _: None, invalidate_absent_pods=None)
    executor = ClusterExecutor(store, SimpleNamespace(namespace=config.namespace), config,
                               object_ca_config_map=values["objectCAConfigMap"])
    profile, = profiles
    for route, handler in (("dataset_download", "cli.dataset_transfer"), ("dataset_inspection", "dataset.inspect"),
                           ("dataset_preview", "dataset.preview")):
        assert executor.resolve_profile(route, handler) == profile
    with pytest.raises(ValueError):
        executor.resolve_profile("dataset_export", "cli.dataset_export")
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    data = GenerationService(SimpleNamespace(directory=tmp_path, cluster_execution=ClusterService(executor)), list)
    data.dataset_assets = object()
    selected, handler, invocation = data.import_worker_request("sample", include_preview=True)
    assert selected == profile and handler == "dataset.import_inspected"
    assert executor.resolve_profile("dataset_import", handler) == selected
    assert invocation["request"]["initial_preview"] and invocation["request"]["inspection_sha256"]
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256,
                "requirements": profile.resources.to_dict(), "callback_url": config.callback_url,
                "image_digest": profile.image, "handler": handler,
                "payload": {"schema": OBJECT_SCHEMA, "invocation": invocation}}
    job = executor._manifest({"attempt_id": "fixture", "job_name": "sample", "request_sha256": "a" * 64,
                              "envelope": envelope})
    pod = job["spec"]["template"]["spec"]
    assert pod["priorityClassName"] == "batch" and pod["preemptionPolicy"] == "Never"
    assert pod["serviceAccountName"] == values["workerServiceAccount"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["callback-ca"]["configMap"]["name"] == "callback-ca-v1"
    assert volumes["object-ca"]["configMap"]["name"] == "object-ca-v1"
    init, = pod["initContainers"]
    worker, = pod["containers"]
    for container in (init, worker):
        budget = container["resources"]
        assert budget["requests"] == budget["limits"] == {"cpu": "2", "memory": "2048Mi", "ephemeral-storage": "3072Mi"}
        env = {e["name"]: e.get("value") for e in container["env"]}
        mounts = {m["name"]: m["mountPath"] for m in container["volumeMounts"]}
        assert env["SIM_PLATFORM_CONTROLLER_CA"] == mounts["callback-ca"] + "/ca.crt"
        assert env["SSL_CERT_FILE"] == mounts["object-ca"] + "/ca.crt"


def test_internal_callback_reaches_grant_validation_without_helm(monkeypatch):
    import asyncio
    import httpx
    from fastapi import FastAPI
    from local_platform.app.auth import mount_authentication
    from local_platform.app.http import mount_local_middleware
    from local_platform.cluster_execution.api import mount_worker_callbacks
    from local_platform.cluster_execution.protocol import AttemptProtocol

    values = cpu_values("sim-workers", "sim-workers")
    config = ClusterConfiguration.from_dict(values["clusterConfiguration"])
    endpoint = urlsplit(config.callback_url)
    assert (endpoint.scheme, endpoint.hostname, endpoint.port or 443) == ("https", CALLBACK, 443)
    monkeypatch.setenv("SIM_PLATFORM_ALLOWED_HOSTS", values["allowedHosts"])
    app = FastAPI()
    mount_authentication(app, "a" * 32)
    mount_local_middleware(app)
    mount_worker_callbacks(app, "/internal/v1/attempts", lambda: AttemptProtocol(None, config), internal=True)

    async def check_hosts():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
            protected = await client.get("http://trial.localhost:18080/api/datasets")
            assert protected.status_code == 401 and protected.headers["WWW-Authenticate"] == "Bearer"
            # Exercise the real host middleware and grant route without calling a live authority.
            url = config.callback_url + "/attempts/fixture/grant"
            body = {"pod_uid": "pod", "fencing_token": 1}
            response = await client.post(url, json=body)
            assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", "evidence"]
            denied = await client.post(url, headers={"Host": "unknown.invalid"}, json=body)
            assert denied.status_code == 400

    asyncio.run(check_hosts())


@pytest.mark.parametrize("field", ["cpu_slots", "memory_mib", "gpu_memory_mib", "ephemeral_storage_mib"])
def test_cpu_sizing_requires_the_complete_resource_vector(field):
    values = cpu_values("sim-workers", "sim-workers")
    del values["clusterConfiguration"]["profiles"][0]["resources"][field]
    with pytest.raises(ValueError, match="Resources"):
        sizing_profiles(values, offline=True)


@pytest.mark.parametrize("field", ["workerServiceAccount", "workloadNamespace"])
def test_cpu_sizing_refuses_conflicting_helm_identity(field):
    values = cpu_values("sim-workers", "sim-workers")
    values[field] = "other"
    with pytest.raises(ValueError, match=field):
        sizing_profiles(values, offline=False)


@pytest.mark.parametrize("configured", ["", "sim-workers"])
def test_render_worker_authority_and_network_peers(tmp_path, configured):
    workers = configured or CONTROL
    result = render(tmp_path, configured, workers)
    assert result.returncode == 0, result.stderr
    resources = {(obj["kind"], obj["metadata"]["name"]): obj for obj in yaml.safe_load_all(result.stdout)}

    for key in [("ServiceAccount", "worker"), ("Role", "platform-execution"), ("RoleBinding", "platform-execution"),
                ("NetworkPolicy", "platform-worker"), ("ResourceQuota", "platform-batch"), ("ResourceQuota", "platform-namespace")]:
        assert resources[key]["metadata"]["namespace"] == workers
    binding = resources["RoleBinding", "platform-execution"]
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "platform-orchestrator", "namespace": CONTROL}]
    assert resources["ServiceAccount", "worker"]["automountServiceAccountToken"] is False
    values = cpu_values(configured, workers)
    document = resources["ConfigMap", "sim-platform-cluster-config"]["data"]["cluster.json"]
    config = ClusterConfiguration.from_dict(json.loads(document))
    assert config.namespace == workers and config.callback_url == f"https://{CALLBACK}/internal/v1"
    assert resources["ResourceQuota", "platform-namespace"]["spec"] == {"hard": values["namespaceQuota"]}
    batch = resources["ResourceQuota", "platform-batch"]["spec"]
    assert batch["hard"] == values["workerQuota"]["hard"]
    assert batch["scopeSelector"]["matchExpressions"][0]["values"] == ["batch"]
    # Browser Origin carries the explicit port for a non-default HTTP(S) endpoint.
    proxy = resources["ConfigMap", "platform-web-proxy"]["data"]["api.location"]
    assert "proxy_set_header Host $http_host;" in proxy
    callback = resources["ConfigMap", "platform-web-proxy"]["data"]["callbacks.server"]
    assert "listen 8443 ssl;" in callback and "proxy_set_header Host $host;" in callback
    service_port, = resources["Service", "platform-callbacks"]["spec"]["ports"]
    assert (service_port["port"], service_port["targetPort"]) == (443, "callbacks")
    web, = resources["Deployment", "platform-web"]["spec"]["template"]["spec"]["containers"]
    assert {"name": "callbacks", "containerPort": 8443} in web["ports"]
    api, = resources["Deployment", "platform-api"]["spec"]["template"]["spec"]["containers"]
    assert next(e["value"] for e in api["env"] if e["name"] == "SIM_PLATFORM_ALLOWED_HOSTS") == values["allowedHosts"]
    for role in ("api", "orchestrator", "web"):
        deploy = resources["Deployment", "platform-" + role]
        assert deploy["metadata"].get("namespace", CONTROL) == CONTROL
        assert resources["NetworkPolicy", "platform-" + role]["metadata"]["namespace"] == CONTROL
    for role in ("worker", "api", "orchestrator"):
        rules = resources["NetworkPolicy", "platform-" + role]["spec"]["egress"]
        assert any({"port": 8333, "protocol": "TCP"} in rule["ports"] for rule in rules)

    routes = [("web", "ingress", 8443, workers, None), ("worker", "egress", 8443, CONTROL, "web"),
              ("worker", "ingress", 8081, CONTROL, "orchestrator"), ("orchestrator", "egress", 8081, workers, None)]
    for role, direction, port, namespace, component in routes:
        rules = resources["NetworkPolicy", "platform-" + role]["spec"][direction]
        rule, = [r for r in rules if any(p["port"] == port for p in r["ports"])]
        peer, = rule["from" if direction == "ingress" else "to"]
        assert peer["namespaceSelector"] == {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
        selector = peer["podSelector"]
        assert selector["matchLabels"]["app.kubernetes.io/instance"] == RELEASE
        if component:
            assert selector["matchLabels"]["app.kubernetes.io/component"] == component
        else:
            assert selector["matchExpressions"] == [{"key": "execution.sim-platform.io/attempt", "operator": "Exists"}]


def test_web_waits_for_the_selected_dataset_worker_without_extending_other_routes(tmp_path):
    cfg = cpu_values("sim-workers", "sim-workers")["clusterConfiguration"]
    slow = dict(cfg["profiles"][0], id="slow", handlers=["dataset.preview", "cli.dataset_export"])
    slow["budgets"] = dict(slow["budgets"], wall_seconds=1800)
    cfg["profiles"].append(slow)
    cfg["routes"].update(dataset_preview="slow", **{"cli.dataset_export": "slow"})
    result = render(tmp_path, "sim-workers", "sim-workers", clusterConfiguration=cfg)
    assert result.returncode == 0, result.stderr
    config = next(obj["data"] for obj in yaml.safe_load_all(result.stdout)
                  if obj["kind"] == "ConfigMap" and obj["metadata"]["name"] == "platform-web-proxy")
    normal, *routes = config["api.location"].split("location ~ ")
    assert "proxy_read_timeout 300s;" in normal
    assert "proxy_next_upstream off;" not in normal
    assert len(routes) == 4
    for path, seconds in (("episodes/", 2790), ("download", 1590), ("exports", 2790), ("datasets/import", 1590)):
        item, = [location for location in routes if path in location.split("{", 1)[0]]
        assert f"proxy_read_timeout {seconds}s;" in item and "proxy_next_upstream off;" in item
    assert "proxy_read_timeout" not in config["callbacks.server"]


def test_render_refuses_worker_namespace_disagreement(tmp_path):
    result = render(tmp_path, "sim-workers", CONTROL)
    assert result.returncode != 0
    assert "configured workload namespace" in result.stderr


def test_render_rejects_a_nested_namespace_quota(tmp_path):
    result = render(tmp_path, "", CONTROL, namespaceQuota={"hard": {"pods": "2"}})
    assert result.returncode != 0 and "flat resource map" in result.stderr


def test_private_object_ca_is_projected_into_the_control_plane(tmp_path):
    result = render(tmp_path, "sim-workers", "sim-workers", objectCAConfigMap="private-ca-v1")
    assert result.returncode == 0, result.stderr
    pods = {obj["metadata"]["name"]: obj["spec"]["template"]["spec"]
            for obj in yaml.safe_load_all(result.stdout) if obj["kind"] == "Deployment"}
    for role in ("api", "orchestrator", "web"):
        pod = pods["platform-" + role]
        container, = pod["containers"]
        env = {item["name"]: item.get("value") for item in container.get("env", [])}
        volumes = {v["name"]: v for v in pod["volumes"]}
        mounts = {m["name"]: m for m in container["volumeMounts"]}
        if role == "web":
            assert "object-ca" not in volumes and "object-ca" not in mounts and "AWS_CA_BUNDLE" not in env
            continue
        assert volumes["object-ca"]["configMap"] == {
            "name": "private-ca-v1", "items": [{"key": "ca.crt", "path": "ca.crt"}]}
        assert mounts["object-ca"]["readOnly"] is True
        assert env["SSL_CERT_FILE"] == env["AWS_CA_BUNDLE"] == mounts["object-ca"]["mountPath"] + "/ca.crt"
        assert env.get("SIM_PLATFORM_WORKER_OBJECT_CA_CONFIG_MAP") == (
            "private-ca-v1" if role == "orchestrator" else None)


@pytest.mark.parametrize("overrides,error", [
    ({"objectCAConfigMap": "private-v1", "allowHttpObjectStore": True}, "requires HTTPS"),
    ({"objectCAConfigMap": "../wrong"}, "must be a DNS label"),
])
def test_rejects_invalid_object_trust(tmp_path, overrides, error):
    result = render(tmp_path, "sim-workers", "sim-workers", **overrides)
    assert result.returncode != 0 and error in result.stderr


def test_migrated_root_is_persistent_only_for_controllers(tmp_path):
    claim = "restored-domain"
    result = render(tmp_path, "sim-workers", "sim-workers", controllerDataClaim=claim)
    assert result.returncode == 0, result.stderr
    deployments = {obj["metadata"]["name"]: obj["spec"]["template"]["spec"]
                   for obj in yaml.safe_load_all(result.stdout) if obj["kind"] == "Deployment"}
    for role in ("api", "web", "orchestrator"):
        pod = deployments["platform-" + role]
        container, = pod["containers"]
        volumes = {v["name"]: v for v in pod["volumes"]}
        mounts = {m["name"]: m for m in container["volumeMounts"]}
        env = {e["name"]: e.get("value") for e in container.get("env", [])}
        if role == "orchestrator":
            assert volumes["controller-data"]["persistentVolumeClaim"] == {"claimName": claim}
            assert mounts["controller-data"] == {
                "name": "controller-data", "mountPath": env["SIM_PLATFORM_DATA"], "subPath": "platform"
            }
            assert pod["securityContext"]["fsGroupChangePolicy"] == "OnRootMismatch"
            assert env["SIM_PLATFORM_RUNTIME_HOME"] == "/state/home" and "emptyDir" in volumes["state"]
        else:
            assert "controller-data" not in mounts and "controller-data" not in volumes
            if role == "api":
                assert env["SIM_PLATFORM_DATA"] == "/state/platform"
    invalid = render(tmp_path, "sim-workers", "sim-workers", controllerDataClaim=claim,
                     generationPublicationReadClaim=claim)
    assert invalid.returncode != 0 and "controllerDataClaim" in invalid.stderr


def test_control_cache_state_and_scratch_share_the_pod_limit(tmp_path):
    from local_platform.cluster_execution.models import resource_quantity

    rendered = render(tmp_path, "sim-workers", "sim-workers")
    assert rendered.returncode == 0, rendered.stderr
    for doc in yaml.safe_load_all(rendered.stdout):
        if doc["kind"] != "Deployment" or doc["metadata"]["name"].endswith("-web"):
            continue
        pod = doc["spec"]["template"]["spec"]
        container, = pod["containers"]
        limit = resource_quantity(container["resources"]["limits"]["ephemeral-storage"])
        volumes = {v["name"]:resource_quantity(v["emptyDir"]["sizeLimit"]) for v in pod["volumes"] if "emptyDir" in v}
        assert 0 < sum(volumes.values()) < limit
        assert set(volumes) == {"state", "scratch", "object-cache"}
        env = {v["name"]:v for v in container["env"]}
        assert env["SIM_PLATFORM_DATA"]["value"] == "/state/platform"
        assert resource_quantity(env["SIM_PLATFORM_OBJECT_CACHE_VOLUME_SIZE"]["value"]) == volumes["object-cache"]
