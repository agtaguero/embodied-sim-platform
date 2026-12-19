"""Cross-check the dormant data services and the application Chart's peer conventions."""

from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from scripts.dev import release_inventory

KUBE = Path(__file__).resolve().parents[2] / "config" / "kubernetes"
INSTANCE = "app.kubernetes.io/instance"
COMPONENT = "app.kubernetes.io/component"
ATTEMPT = "execution.sim-platform.io/attempt"

# Linux/amd64 descriptors selected from the upstream index in images/catalog.json.
AMD64 = {
    "sha256:cd0e9518bda5f2ea667ff84d22795d089720c883f288e215d97ce57437e8ef37":
        "sha256:d755a91aff87574a57060f86ecc0d55f83ccb51ceec6ec6f904c1210d018d998",
    "sha256:ccad23e18639c8b98cee17e7100b95830a06077b56d8e5b006d6dcf8ec5e94a0":
        "sha256:972ba30c529dfc72a6a12ed427e94d99c7b6a6e59d97bfa52be0a849f43e2cc9",
}


@pytest.fixture(scope="module")
def objects():
    rows = list(yaml.safe_load_all((KUBE / "workstation-data.example.yaml").read_text()))
    assert all(x["metadata"]["namespace"] == "sim-local-data" for x in rows)
    by_name = {(x["kind"], x["metadata"]["name"]): x for x in rows}
    assert len(by_name) == len(rows)
    assert {kind for kind, _ in by_name} == {"Service", "NetworkPolicy", "StatefulSet", "ConfigMap"}
    return by_name


def matches(selector, labels):
    assert selector.keys() <= {"matchLabels", "matchExpressions"}
    for rule in selector.get("matchExpressions", []):
        value = labels.get(rule["key"])
        if rule["operator"] == "In":
            if value not in rule["values"]:
                return False
        else:
            assert rule["operator"] == "Exists"
            if value is None:
                return False
    return selector.get("matchLabels", {}).items() <= labels.items()


@pytest.mark.parametrize("server,role,uid,port", [
    ("postgresql", "postgres", 999, 5432),
    ("seaweedfs", "seaweedfs", 1000, 8333),
])
def test_isolated_data_endpoints(objects, server, role, uid, port):
    workload = objects["StatefulSet", server]
    state = workload["spec"]
    assert state["replicas"] == 0 and state["updateStrategy"] == {"type": "OnDelete"}
    pod = state["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    sc = pod["securityContext"]
    assert sc["runAsNonRoot"] and sc["fsGroup"] == uid == sc["runAsUser"] == sc["runAsGroup"]
    container, = pod["containers"]
    assert container["securityContext"]["readOnlyRootFilesystem"]
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    ref = urlsplit("//" + container["image"])
    assert ref.hostname == "registry.invalid"
    image = release_inventory.read(KUBE / "images/catalog.json")[role]
    repo, digest = release_inventory.split_ref(ref.path.removeprefix("/"))
    assert repo == release_inventory.NAMESPACE + "/" + role and digest == AMD64[image["digest"]]
    assert pod["nodeSelector"] == {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"}
    assert "command" not in container
    assert workload["metadata"]["annotations"]["execution.sim-platform.io/upstream-index"] == image["digest"]
    labels = state["template"]["metadata"]["labels"]
    assert labels == state["selector"]["matchLabels"] == {INSTANCE: "sim-local", "app.kubernetes.io/name": server}
    anti, = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert anti["topologyKey"] == "kubernetes.io/hostname" and anti["labelSelector"] == state["selector"]
    endpoint, = container["ports"]
    assert endpoint["containerPort"] == port
    assert container["readinessProbe"]["tcpSocket"]["port"] == endpoint["name"]
    assert state["serviceName"] != server
    for name in (state["serviceName"], server):
        service = objects["Service", name]["spec"]
        assert service.get("type", "ClusterIP") == "ClusterIP" and service["selector"] == labels
        assert (service.get("clusterIP") == "None") == (name != server)
        assert service["ports"] == [dict(name=endpoint["name"], protocol="TCP", port=port, targetPort=endpoint["name"])]

    policy, = (x["spec"] for (kind, _), x in objects.items()
               if kind == "NetworkPolicy" and matches(x["spec"]["podSelector"], labels))
    assert set(policy["policyTypes"]) == {"Ingress", "Egress"} and policy["egress"] == []
    rule, = policy["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": port}]
    peers = rule["from"]
    assert all(peer.keys() == {"namespaceSelector", "podSelector"} for peer in peers)
    for namespace in ("system", "jobs", "qual", "other"):
        ns = {"kubernetes.io/metadata.name": "sim-local-" + namespace}
        for component in ("api", "orchestrator", "web", None):
            for instance in ("sim-local", "unrelated"):
                for attempt in (False, True):
                    source = {INSTANCE: instance}
                    if component:
                        source[COMPONENT] = component
                    if attempt:
                        source[ATTEMPT] = "a"
                    allowed = any(matches(p["namespaceSelector"], ns) and matches(p["podSelector"], source) for p in peers)
                    control = namespace == "system" and component in {"api", "orchestrator"}
                    worker = namespace == "jobs" and attempt and server == "seaweedfs"
                    assert allowed == (instance == "sim-local" and (control or worker))


def test_files_are_mounted_at_the_paths_used_by_the_entrypoints(objects):
    secret_keys = {}
    for name in ("postgresql", "seaweedfs"):
        pod = objects["StatefulSet", name]["spec"]["template"]["spec"]
        container, = pod["containers"]
        mounts = {m["name"]: m for m in container["volumeMounts"]}
        assert mounts.keys() == {v["name"] for v in pod["volumes"]}
        paths = {}
        claims = {}
        writable = set()
        for v in pod["volumes"]:
            mount = mounts[v["name"]]
            path = mount["mountPath"]
            if "secret" in v:
                secret = v["secret"]
                assert mount["readOnly"] and secret["defaultMode"] == 0o440
                assert secret["secretName"] not in secret_keys
                secret_keys[secret["secretName"]] = {q["key"] for q in secret["items"]}
                for item in secret["items"]:
                    paths[path + "/" + item["path"]] = item["key"]
            elif "configMap" in v:
                assert mount["readOnly"] and name == "postgresql"
                hba = objects["ConfigMap", v["configMap"]["name"]]
                assert hba["immutable"] and path == "/etc/sim-pg"
                assert hba["data"]["pg_hba.conf"].splitlines() == [
                    "local all all scram-sha-256", "hostnossl all all all reject",
                    "hostssl all postgres all reject", "hostssl all all all scram-sha-256",
                ]
                paths[path + "/pg_hba.conf"] = "pg_hba.conf"
            elif "persistentVolumeClaim" in v:
                claims[path] = v["persistentVolumeClaim"]["claimName"]
            else:
                assert v["emptyDir"]["sizeLimit"] and not mount.get("readOnly")
                writable.add(path)
        assert writable == ({"/tmp", "/run/postgresql"} if name == "postgresql" else {"/tmp"})
        command, *args = container["args"]
        if name == "postgresql":
            assert command == "postgres" and claims == {"/var/lib/postgresql/data": "sim-pg"}
            env = {v["name"]: v["value"] for v in container["env"]}
            assert "POSTGRES_PASSWORD" not in env
            assert paths[env["POSTGRES_PASSWORD_FILE"]] == "password"
            assert Path(env["PGDATA"]).parent.as_posix() in claims
            assert args[::2] == ["-c"] * len(args[1::2])
            settings = dict(a.split("=", 1) for a in args[1::2])
            assert settings["ssl"] == "on" and paths[settings["hba_file"]] == "pg_hba.conf"
            assert paths[settings["ssl_cert_file"]] == "tls.crt"
            assert paths[settings["ssl_key_file"]] == "tls.key"
        else:
            assert command == "mini" and claims == {"/data": "sim-s3"}
            flags = dict(a.split("=", 1) for a in args)
            assert flags["-dir"] in claims and flags["-s3.port"] == "8333" and flags["-s3.port.https"] == "0"
            assert flags["-s3.autoCreateBucket"] == flags["-admin.ui"] == flags["-webdav"] == "false"
            assert paths[flags["-s3.config"]] == "s3.json"
            assert paths[flags["-s3.cert.file"]] == "tls.crt" and paths[flags["-s3.key.file"]] == "tls.key"
    assert len(secret_keys) == 4
