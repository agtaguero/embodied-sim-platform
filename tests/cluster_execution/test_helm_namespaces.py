"""Check Helm's actual job authority and network peers in both deployment layouts."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


CHART = Path(__file__).resolve().parents[2] / "config/kubernetes/chart"
CONTROL = "sim-control"
RELEASE = "platform"


def render(tmp_path, worker_namespace, configuration_namespace, **overrides):
    helm = shutil.which("helm")
    if helm is None:
        pytest.skip("Rendering Kubernetes deployment resources requires Helm")
    peer = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "infra"}}}
    image = "example.invalid/image@sha256:" + "a" * 64
    values = {
        "images": {"control": image, "web": image},
        "allowedHosts": f"platform-api,platform-callbacks.{CONTROL}.svc",
        "workloadNamespace": worker_namespace,
        "workerServiceAccount": "worker",
        "workerQuota": {"priorityClasses": ["batch"], "hard": {"pods": "3"}},
        "namespaceQuota": {"requests.ephemeral-storage": "3Gi", "requests.nvidia.com/gpu": "0"},
        "callbackTLS": {"secretName": "internal-tls"},
        "networkPolicy": {"enabled": True, "objectPeers": [peer], "databasePeers": [peer], "kubernetesPeers": [peer]},
        "clusterConfiguration": {
            "schema": "sim-platform-cluster.v1", "artifact_backend": "s3", "namespace": configuration_namespace,
            "labels": {"app.kubernetes.io/instance": RELEASE}, "routes": {"probe": "cpu"},
            "profiles": [{"id": "cpu", "image": image, "service_account": "worker",
                          "handlers": ["system.resource_probe"], "resources": {"cpu_slots": 1, "memory_mib": 256}}],
            "callback_url": f"https://{RELEASE}-callbacks.{CONTROL}.svc/internal/v1",
        },
    }
    values.update(overrides)
    path = tmp_path / "values.json"
    path.write_text(json.dumps(values))
    return subprocess.run([helm, "template", RELEASE, str(CHART), "-n", CONTROL, "-f", str(path)],
                          text=True, capture_output=True, check=False)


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
    assert resources["ResourceQuota", "platform-namespace"]["spec"] == {
        "hard": {"requests.ephemeral-storage": "3Gi", "requests.nvidia.com/gpu": "0"}
    }
    assert resources["ResourceQuota", "platform-batch"]["spec"]["hard"] == {"pods": "3"}
    # Browser Origin carries the explicit port for a non-default HTTP(S) endpoint.
    proxy = resources["ConfigMap", "platform-web-proxy"]["data"]["api.location"]
    assert "proxy_set_header Host $http_host;" in proxy
    for role in ("api", "orchestrator", "web"):
        deploy = resources["Deployment", "platform-" + role]
        assert deploy["metadata"].get("namespace", CONTROL) == CONTROL
        assert resources["NetworkPolicy", "platform-" + role]["metadata"]["namespace"] == CONTROL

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
