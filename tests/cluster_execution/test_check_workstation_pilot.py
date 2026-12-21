"""Exercise the real pilot chart, without credentials, published images or a cluster."""

from copy import deepcopy
from hashlib import sha256
import json
import shutil
import subprocess

import pytest
import yaml

from scripts.dev import check_workstation_pilot as pilot, plan_cpu_checks


def _pin(path, raw):
    path.write_bytes(raw)
    return [str(path), sha256(raw).hexdigest()]


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    if not shutil.which("helm"):
        pytest.skip("Checking final pilot manifests requires Helm")
    jobs = {}
    for i, role in enumerate(("control", "web", "worker-data")):
        image = "registry.example.test/platform/" + role + "@sha256:" + str(i + 1) * 64
        jobs[role] = {"spec": {"template": {"spec": {"containers": [{"image": image}]}}}}
    seed = plan_cpu_checks._workstation(jobs, [("192.0.2.10", "6443")], "cpu-checks", "controller-pilot")
    values = seed["values"]
    path = tmp_path_factory.mktemp("pilot") / "site.json"
    path.write_text(json.dumps(values))
    rendered = subprocess.check_output(["helm", "template", seed["release"], str(pilot.KUBE / "chart"),
                                        "-n", seed["namespace"], "-f", path])
    raw = (pilot.KUBE / "workstation-data.example.yaml").read_bytes()
    data = raw.replace(b"registry.invalid/", b"registry.example.test/")
    return values, rendered, data


def _args(tmp_path, phase, values, rendered, data):
    return ["--phase", phase, "--values", *_pin(tmp_path / "values", json.dumps(values).encode()),
            "--rendered", *_pin(tmp_path / "rendered", rendered), "--data", *_pin(tmp_path / "data", data)]


@pytest.mark.parametrize("phase,replicas", [("prepare", 0), ("running", 1)])
def test_five_workloads_are_reviewed_offline(sample, tmp_path, phase, replicas, capsys):
    values, rendered, data = sample
    if replicas:
        data = data.replace(b"replicas: 0", b"replicas: 1")
    args = _args(tmp_path, phase, values, rendered, data)
    assert pilot.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["data_replicas_each"] == replicas and output["desired_replicas"] == 3 + 2 * replicas
    assert output["intended_routes"] == 8
    assert output["site_verified"] is output["deployed"] is False
    assert output["input_sha256"] == {k: args[args.index("--" + k) + 2] for k in ("values", "rendered", "data")}
    assert "/tmp" not in json.dumps(output) and "example.test" not in json.dumps(output)
    (tmp_path / "data").write_bytes(data + b"\n")
    with pytest.raises(SystemExit) as exc:
        pilot.main(args)
    assert exc.value.code == 2


@pytest.mark.parametrize("fault", [
    "not-started", "duplicate", "registry", "digest", "service", "headless", "data-namespace", "selector",
    "duplicate-pvc", "extra-mount", "wrong-path", "db-identity", "object-ca", "callback-ca", "callback-url",
    "allowed-host", "proxy", "api-port", "blocked-worker", "blocked-db", "wrong-cluster", "image",
    "broad-service", "probe", "projected-ca", "data-root", "replica-type",
])
def test_mismatched_pilot_never_passes(sample, fault):
    values, rendered, raw = sample
    values = deepcopy(values)
    app = list(yaml.safe_load_all(rendered))
    data = list(yaml.safe_load_all(raw))
    rows = {(r["kind"], r["metadata"]["name"]): r for r in app + data}
    for role in pilot.DATA:
        rows["StatefulSet", role]["spec"]["replicas"] = 1
    db = rows["StatefulSet", "postgresql"]["spec"]
    controller = rows["Deployment", "sim-local-orchestrator"]["spec"]["template"]["spec"]
    volumes = {v["name"]: v for v in controller["volumes"]}
    config = values["clusterConfiguration"]
    if fault == "not-started":
        db["replicas"] = 0
    elif fault == "duplicate":
        app.append(app[0])
    elif fault == "registry":
        data = list(yaml.safe_load_all(raw.replace(b"registry.example.test/", b"registry.invalid/")))
    elif fault == "digest":
        db["template"]["spec"]["containers"][0]["image"] = values["images"]["web"]
    elif fault == "broad-service":
        rows["Service", "sim-local-api"]["spec"]["selector"].pop("app.kubernetes.io/component")
    elif fault == "probe":
        controller["containers"][0]["readinessProbe"]["httpGet"]["port"] = "unmapped"
    elif fault == "projected-ca":
        volumes["object-ca"]["configMap"]["items"] = []
    elif fault == "data-root":
        next(m for m in db["template"]["spec"]["containers"][0]["volumeMounts"] if m["name"] == "db")["mountPath"] = "/tmp"
    elif fault == "replica-type":
        rows["Deployment", "sim-local-web"]["spec"]["replicas"] = True
    elif fault == "service":
        rows["Service", "sim-local-callbacks"]["spec"]["ports"][0]["targetPort"] = "http"
    elif fault == "headless":
        db["serviceName"] = "seaweedfs-internal"
    elif fault == "data-namespace":
        for item in data:
            item["metadata"]["namespace"] = "another"
    elif fault == "selector":
        rows["Service", "seaweedfs"]["spec"]["selector"]["app.kubernetes.io/name"] = "postgresql"
    elif fault == "duplicate-pvc":
        db["template"]["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] = "sim-s3"
    elif fault == "extra-mount":
        controller["volumes"].append({"name": "foreign", "persistentVolumeClaim": {"claimName": "unexpected"}})
    elif fault == "wrong-path":
        next(m for m in controller["containers"][0]["volumeMounts"] if m["name"] == "objects")["mountPath"] = "/other"
    elif fault == "db-identity":
        volumes["database"]["secret"]["secretName"] = "sim-platform-api-database"
    elif fault == "object-ca":
        volumes["object-ca"]["configMap"]["name"] = "a-different-ca"
    elif fault == "callback-ca":
        config["callback_ca_config_map"] = ""
    elif fault == "callback-url":
        config["callback_url"] = "https://sim-local-callbacks.other.svc/internal/v1"
    elif fault == "allowed-host":
        values["allowedHosts"] = "localhost"
    elif fault == "proxy":
        rows["ConfigMap", "sim-local-web-proxy"]["data"]["callbacks.server"] = ""
    elif fault == "api-port":
        rows["Service", "sim-local-api"]["spec"]["ports"][0]["port"] = 8080
    elif fault == "blocked-worker":
        rows["NetworkPolicy", "sim-local-worker"]["spec"]["egress"] = []
    elif fault == "blocked-db":
        rows["NetworkPolicy", "postgresql"]["spec"]["ingress"][0]["ports"][0]["port"] = 5433
    elif fault == "wrong-cluster":
        rows["ConfigMap", "sim-platform-cluster-config"]["data"]["cluster.json"] = "{}"
    else:
        controller["containers"][0]["image"] = values["images"]["web"]
    with pytest.raises((ValueError, KeyError)):
        pilot.inspect(values, app, data, phase="running")


def test_manifest_reader_rejects_duplicate_fields_and_never_echoes_input(tmp_path, capsys):
    bad = b"kind: ConfigMap\nmetadata:\n  name: repeated\n  name: test-sentinel\n"
    args = _args(tmp_path, "prepare", {}, bad, b"")
    with pytest.raises(ValueError, match="mapping keys"):
        pilot._documents(*args[6:8])
    with pytest.raises(SystemExit) as exc:
        pilot.main(args)
    assert exc.value.code == 2 and "test-sentinel" not in capsys.readouterr().err
