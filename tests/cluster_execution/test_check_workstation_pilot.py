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


@pytest.mark.parametrize("suspended, revision", [(False, 4), (True, 9)])
def test_release_readback_uses_the_rendered_revision_and_its_controller_count(sample, tmp_path, monkeypatch,
                                                                            suspended, revision):
    from types import SimpleNamespace
    from scripts.dev import release_site

    values, rendered, _ = deepcopy(sample)
    release, namespace = "sim-local", "sim-local-system"
    if suspended:
        values["replicas"].update(api=0, orchestrator=0)
        path = tmp_path / "paused.json"
        path.write_text(json.dumps(values))
        rendered = subprocess.check_output(["helm", "template", release, str(pilot.KUBE / "chart"),
                                            "-n", namespace, "-f", path])
    values = {**yaml.safe_load((pilot.KUBE / "chart/values.yaml").read_bytes()), **values}
    deployments, sets, pods, configs = {}, {}, {}, {}
    for doc in yaml.safe_load_all(rendered):
        name = doc["metadata"]["name"]
        if doc["kind"] == "ConfigMap":
            configs[name] = doc
        if doc["kind"] != "Deployment":
            continue
        spec = doc["spec"]
        count = spec["replicas"]
        doc["metadata"].update(uid=name, generation=2)
        doc["status"] = dict(observedGeneration=2, readyReplicas=count, updatedReplicas=count)
        deployments[name] = doc
        labels = ",".join(k + "=" + v for k, v in spec["selector"]["matchLabels"].items())
        owner = dict(uid="rs-" + name, ownerReferences=[dict(uid=name, controller=True)])
        sets[labels] = dict(items=[dict(metadata=owner)])
        pod = deepcopy(spec["template"])
        pod["metadata"].update(uid=name + "-pod", ownerReferences=[dict(uid=owner["uid"], controller=True)])
        statuses = [dict(name=c["name"], ready=True, imageID=c["image"]) for c in pod["spec"]["containers"]]
        pod["status"] = dict(phase="Running", containerStatuses=statuses)
        pods[labels] = dict(items=[pod] if count else [])

    def read(command):
        if command[0] == "fixture-helm":
            assert command[1:] == ["-n", namespace, "get", "manifest", release, "--revision", str(revision)]
            return rendered
        assert command[:2] == ["fixture-kube", "get"] and command[-2:] == ["-o", "json"]
        objects = {"deployment": deployments, "replicasets": sets, "pods": pods, "configmap": configs}
        return json.dumps(objects[command[2]][command[-3]]).encode()

    monkeypatch.setattr(subprocess, "check_output", read)
    registry = SimpleNamespace(closure=lambda _, d: [d], manifest=lambda *_: (None, None, b"{}"))
    target = dict(namespace=namespace, release=release, helm=["fixture-helm"], suspended=suspended)
    digests = {k: v.split("@")[1] for k, v in values["images"].items()}
    observed, recovery = release_site._chart_workloads(target, revision, values, ["fixture-kube"], registry, digests)
    assert recovery["manifestSha256"] == sha256(rendered).hexdigest()
    assert {name: len(ids) for name, ids in observed.items()} == values["replicas"]


def _args(tmp_path, phase, values, rendered, data):
    return ["--phase", phase, "--values", *_pin(tmp_path / "values", json.dumps(values).encode()),
            "--rendered", *_pin(tmp_path / "rendered", rendered), "--data", *_pin(tmp_path / "data", data)]


def _data_for_phase(raw, phase):
    data = list(yaml.safe_load_all(raw))
    for row in data:
        if row["kind"] != "StatefulSet":
            continue
        if phase != "prepare":
            row["spec"]["replicas"] = 1
        if phase == "running" and row["metadata"]["name"] == "postgresql":
            pod = row["spec"]["template"]["spec"]
            server, = pod["containers"]
            pod["volumes"] = [v for v in pod["volumes"] if v["name"] != "bootstrap"]
            server["volumeMounts"] = [m for m in server["volumeMounts"] if m["name"] != "bootstrap"]
            server["env"] = [e for e in server["env"] if e["name"] == "PGDATA"]
    return data


def test_isolated_data_service_pull_references_must_match_the_staging_readback(sample, tmp_path, capsys):
    values, rendered, raw = sample
    data = _data_for_phase(raw, "initialize")
    refs = {}
    for name, role in [("postgresql", "postgres"), ("seaweedfs", "seaweedfs")]:
        pod = _pilot_pod(data, "StatefulSet", name)
        server, = pod["containers"]
        refs[role] = server["image"] = server["image"].replace("/sim-platform/", "/sim-platform-build/")
    args = _args(tmp_path, "initialize", values, rendered, yaml.safe_dump_all(data).encode())
    with pytest.raises(SystemExit):
        pilot.main(args)
    pin = _pin(tmp_path / "verified", json.dumps(refs).encode())
    assert pilot.main(args + ["--data-images", *pin]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["input_sha256"]["data_images"] == pin[1] and not output["site_verified"]
    assert "registry.example.test" not in json.dumps(output)
    for index, wrong in enumerate((
        {"postgres": refs["postgres"]},
        dict(refs, postgres=refs["postgres"].replace("registry.", "another.")),
        dict(refs, seaweedfs=refs["seaweedfs"].replace("/sim-platform-build/", "/sim-platform/")),
    )):
        with pytest.raises(SystemExit):
            pilot.main(args + ["--data-images", *_pin(tmp_path / str(index), json.dumps(wrong).encode())])
    # Even identical custom readbacks cannot select a different upstream payload.
    server, = _pilot_pod(data, "StatefulSet", "seaweedfs")["containers"]
    refs["seaweedfs"] = server["image"] = refs["seaweedfs"].split("@")[0] + "@sha256:" + "0" * 64
    with pytest.raises(pilot.PilotMismatch):
        pilot.inspect(values, list(yaml.safe_load_all(rendered)), data, phase="initialize", data_images=refs)


def test_pilot_local_volume_inputs_are_bound_to_the_render(sample, tmp_path, capsys):
    values, rendered, raw = sample
    docs = _data_for_phase(raw, "running")
    for row in docs:
        if row["kind"] == "StatefulSet" and row["metadata"]["name"] == "postgresql":
            mounts = row["spec"]["template"]["spec"]["volumes"]
            next(m for m in mounts if m["name"] == "db")["persistentVolumeClaim"]["claimName"] = "site-pg"
    args = _args(tmp_path, "running", values, rendered, yaml.safe_dump_all(docs).encode())
    layout = json.loads((pilot.KUBE / "workstation-storage.example.json").read_text())
    layout["local_pilot"] = dict(root="/srv/empty/volumes", hostname="node", storage_class="pilot-local")
    for i, zone in enumerate(("fast", "cold"), 1):
        layout["volumes"][zone]["uuid"] = f"00000000-0000-0000-0000-{i:012d}"
    layout["growth"]["objects"]["budget"] = layout["growth"]["controller"]["budget"] = "8Gi"
    args.extend(["--volume-layout", *_pin(tmp_path / "layout", json.dumps(layout).encode())])
    assert pilot.main(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["input_sha256"]["volume_layout"] == args[-1]
    volume_plan = out["local_volumes"]
    assert volume_plan["binding_sha256"] is None and volume_plan["directories_checked"] is False
    assert {d["metadata"]["name"] for d in volume_plan["manifest"]["items"]
            if d["kind"] == "PersistentVolumeClaim"} == {"controller-pilot", "site-pg", "sim-s3"}
    # A generated manifest has no UIDs or bound status and cannot authenticate a readback.
    with pytest.raises(SystemExit) as err:
        pilot.main(args + ["--bound-volumes", *_pin(tmp_path / "pv", json.dumps(volume_plan["manifest"]).encode())])
    assert err.value.code == 2
    with pytest.raises(SystemExit) as err:
        pilot.main(args + ["--expected-binding-sha256", "1" * 64])
    assert err.value.code == 2


@pytest.mark.parametrize("phase,replicas", [("prepare", 0), ("initialize", 1), ("running", 1)])
def test_five_workloads_are_reviewed_offline(sample, tmp_path, phase, replicas, capsys):
    values, rendered, data = sample
    data = yaml.safe_dump_all(_data_for_phase(data, phase)).encode()
    args = _args(tmp_path, phase, values, rendered, data)
    assert pilot.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["data_replicas_each"] == replicas and output["desired_replicas"] == 3 + 2 * replicas
    assert output["intended_routes"] == 8
    assert output["postgres_bootstrap"] is (phase != "running")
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
    "wrong-repository", "tcp-host", "probe-host", "probe-scheme", "missing-host", "repeated-host",
    "partial-cert", "sub-path", "bad-key-path",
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
    elif fault in ("wrong-repository", "tcp-host"):
        pg = db["template"]["spec"]["containers"][0]
        if fault == "wrong-repository":
            pg["image"] = pg["image"].replace("/sim-platform/", "/wrong/")
        else:
            pg["readinessProbe"]["tcpSocket"]["host"] = "elsewhere"
    elif fault in ("probe-host", "probe-scheme", "missing-host", "repeated-host"):
        api, = rows["Deployment", "sim-local-api"]["spec"]["template"]["spec"]["containers"]
        request = api["startupProbe"]["httpGet"]
        if fault == "probe-host":
            request["host"] = "elsewhere"
        elif fault == "probe-scheme":
            request["scheme"] = "HTTPS"
        elif fault == "missing-host":
            request.pop("httpHeaders")
        else:
            request["httpHeaders"].append(dict(name="host", value="other"))
    elif fault in ("partial-cert", "sub-path", "bad-key-path"):
        web = rows["Deployment", "sim-local-web"]["spec"]["template"]["spec"]
        if fault == "partial-cert":
            secret = next(v for v in web["volumes"] if v["name"] == "callbacks")["secret"]
            secret["items"] = [dict(key="tls.crt", path="tls.crt")]
        elif fault == "sub-path":
            mounts = web["containers"][0]["volumeMounts"]
            next(m for m in mounts if m["name"] == "callbacks")["subPath"] = "tls.key"
        else:
            proxy = rows["ConfigMap", "sim-local-web-proxy"]["data"]
            proxy["callbacks.server"] = proxy["callbacks.server"].replace("/tls.key;", "/missing.key;")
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
        pilot.inspect(values, app, data, phase="initialize")


@pytest.mark.parametrize("fault", [
    "wrong-phase", "volume", "mount", "password-file", "init-args", "env-from", "command",
    "secret-projection", "hba", "hba-rules", "tls", "options", "tls-mode", "pgdata",
])
def test_bootstrap_matches_the_exact_pilot_phase(sample, fault):
    values, rendered, raw = sample
    data = _data_for_phase(raw, "initialize")
    db = next(d for d in data if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "postgresql")
    pod = db["spec"]["template"]["spec"]
    server, = pod["containers"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    if fault == "volume":
        pod["volumes"].remove(volumes["bootstrap"])
    elif fault == "mount":
        server["volumeMounts"] = [m for m in server["volumeMounts"] if m["name"] != "bootstrap"]
    elif fault in {"password-file", "init-args"}:
        key = "POSTGRES_PASSWORD_FILE" if fault == "password-file" else "POSTGRES_INITDB_ARGS"
        server["env"] = [e for e in server["env"] if e["name"] != key]
    elif fault == "env-from":
        server["envFrom"] = [{"secretRef": {"name": "extra"}}]
    elif fault == "command":
        server["command"] = ["other"]
    elif fault == "secret-projection":
        volumes["bootstrap"]["secret"]["items"][0]["path"] = "elsewhere"
    elif fault == "hba":
        volumes["hba"]["configMap"]["name"] = "missing"
    elif fault == "hba-rules":
        next(r for r in data if r["kind"] == "ConfigMap")["data"]["pg_hba.conf"] = ""
    elif fault == "tls":
        volumes["tls"]["secret"]["items"].pop()
    elif fault == "options":
        server["args"].pop()
    elif fault == "tls-mode":
        volumes["tls"]["secret"].pop("defaultMode")
    elif fault == "pgdata":
        next(e for e in server["env"] if e["name"] == "PGDATA")["value"] = "/tmp"
    with pytest.raises((ValueError, KeyError)):
        pilot.inspect(values, list(yaml.safe_load_all(rendered)), data,
                      phase="running" if fault == "wrong-phase" else "initialize")


def _pilot_pod(docs, kind, name):
    record, = (r for r in docs if r["kind"] == kind and r["metadata"]["name"] == name)
    return record["spec"]["template"]["spec"]


@pytest.mark.parametrize("role", ["postgresql", "seaweedfs"])
@pytest.mark.parametrize("fault", ["uid", "gid", "override", "no-group"])
def test_data_files_require_the_template_process_and_volume_identity(role, fault):
    raw = (pilot.KUBE / "workstation-data.example.yaml").read_bytes()
    data = _data_for_phase(raw.replace(b"registry.invalid/", b"registry.example.test/"), "initialize")
    pod = _pilot_pod(data, "StatefulSet", role)
    identity = pod["securityContext"]
    container = pod["containers"][0]["securityContext"]
    container["runAsUser"] = identity["runAsUser"]
    rows = pilot._inventory(data, None)
    pilot._servers(rows, {}, "sim-local-data", 1, True)
    if fault == "uid":
        container.pop("runAsUser")
        identity["runAsUser"] += 1
    elif fault == "gid":
        identity["runAsGroup"] += 1
    elif fault == "override":
        container["runAsUser"] += 1
    else:
        identity.pop("fsGroup")
    with pytest.raises(pilot.PilotMismatch, match="identity"):
        pilot._servers(rows, {}, "sim-local-data", 1, True)


@pytest.mark.parametrize("role", ["postgresql", "seaweedfs"])
@pytest.mark.parametrize("fault", ["limit", "request", "missing", "scratch", "extra", "replacement", "template"])
def test_data_service_budgets_match_the_capacity_plan_without_helm(role, fault):
    raw = (pilot.KUBE / "workstation-data.example.yaml").read_bytes()
    data = _data_for_phase(raw.replace(b"registry.invalid/", b"registry.example.test/"), "initialize")
    rows = pilot._inventory(data, None)
    pod = _pilot_pod(data, "StatefulSet", role)
    server, = pod["containers"]
    scratch = next(v for v in pod["volumes"] if v["name"] == "tmp")
    server["resources"]["limits"]["ephemeral-storage"] = "2048Mi"
    if fault == "scratch":
        scratch["emptyDir"]["sizeLimit"] = "0.5Gi"
    pilot._servers(rows, {}, "sim-local-data", 1, True)
    if fault == "limit":
        server["resources"]["limits"]["ephemeral-storage"] = "6Gi"
    elif fault == "request":
        server["resources"]["requests"]["ephemeral-storage"] = "1Mi"
    elif fault == "missing":
        server.pop("resources")
    elif fault == "scratch":
        scratch["emptyDir"]["sizeLimit"] = "4Gi"
    elif fault == "replacement":
        scratch.pop("emptyDir")
        scratch["ephemeral"] = {"volumeClaimTemplate": {}}
    elif fault == "template":
        state = rows["StatefulSet", "sim-local-data", role]["spec"]
        state["volumeClaimTemplates"] = [{"metadata": {"name": "tmp"}}]
    else:
        pod["initContainers"] = [deepcopy(server)]
    with pytest.raises(ValueError):
        pilot._servers(rows, {}, "sim-local-data", 1, True)


@pytest.mark.parametrize("phase", ["prepare", "initialize", "running"])
@pytest.mark.parametrize("fault", ["temporary", "override", "tls", "users", "command", "read-only"])
def test_object_server_requires_persistent_data_and_expected_projections(sample, phase, fault):
    values, rendered, raw = sample
    data = _data_for_phase(raw, phase)
    pod = _pilot_pod(data, "StatefulSet", "seaweedfs")
    server, = pod["containers"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    if fault == "temporary":
        server["args"][server["args"].index("-dir=/data")] = "-dir=/tmp"
    elif fault == "override":
        server["args"].append("-dir=/tmp")
    elif fault == "tls":
        volumes["tls"]["secret"]["items"][0]["path"] = "wrong.crt"
    elif fault == "users":
        volumes["identities"]["secret"]["items"][0]["key"] = "wrong.json"
    elif fault == "command":
        server["command"] = ["another-server"]
    else:
        volumes["data"]["persistentVolumeClaim"]["readOnly"] = True
    with pytest.raises(pilot.PilotMismatch):
        pilot.inspect(values, list(yaml.safe_load_all(rendered)), data, phase=phase)


@pytest.mark.parametrize("fault", ["root", "readonly-claim", "readonly-mount", "nested", "command", "args", "config",
                                   "execution", "domain", "api-root", "api-command", "api-config"])
def test_control_process_must_use_the_verified_mounts(sample, fault):
    values, raw, servers = sample
    rendered = list(yaml.safe_load_all(raw))
    role = "api" if fault.startswith("api-") else "orchestrator"
    pod = _pilot_pod(rendered, "Deployment", "sim-local-" + role)
    process, = pod["containers"]
    mounts = {m["name"]: m for m in process["volumeMounts"]}
    env = {e["name"]: e for e in process["env"]}
    if fault in {"root", "api-root"}:
        env["SIM_PLATFORM_DATA"]["value"] = "/state/platform" if role == "orchestrator" else "/tmp"
    elif fault == "readonly-claim":
        claim = next(v for v in pod["volumes"] if v["name"] == "controller-data")
        claim["persistentVolumeClaim"]["readOnly"] = True
    elif fault == "readonly-mount":
        mounts["controller-data"]["readOnly"] = True
    elif fault == "nested":
        mounts["scratch"]["mountPath"] = "/var/lib/sim-platform/generation"
    elif fault in {"command", "api-command"}:
        process["command"][2] = "another.module"
    elif fault == "args":
        process["args"] = ["--help"]
    elif fault in {"config", "api-config"}:
        env["SIM_PLATFORM_CLUSTER_CONFIG"]["value"] = "/tmp/cluster.json"
    elif fault == "execution":
        env["SIM_PLATFORM_EXECUTION_BACKEND"]["value"] = "local"
    else:
        env["SIM_PLATFORM_DOMAIN_BACKEND"]["value"] = "sqlite"
    with pytest.raises(ValueError):
        pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")


@pytest.mark.parametrize("role,fault", [
    ("api", "missing-token"), ("api", "token-key"), ("api", "token-source"),
    ("orchestrator", "probe"), ("orchestrator", "probe-host"), ("orchestrator", "account"),
    ("orchestrator", "credentials"), ("api", "database-path"), ("orchestrator", "signing-key"),
    ("web", "command"), ("web", "args"), ("web", "proxy"),
    ("web", "container-user"), ("orchestrator", "group"), ("api", "root"),
])
def test_application_processes_require_their_startup_settings(sample, role, fault):
    values, raw, servers = deepcopy(sample)
    rendered = list(yaml.safe_load_all(raw))
    pod = _pilot_pod(rendered, "Deployment", "sim-local-" + role)
    container, = pod["containers"]
    env = {e["name"]: e for e in container.get("env", [])}
    if fault == "missing-token":
        container["env"].remove(env["SIM_PLATFORM_AUTH_TOKEN"])
    elif fault in {"token-key", "token-source"}:
        token = env["SIM_PLATFORM_AUTH_TOKEN"]["valueFrom"]["secretKeyRef"]
        token["key" if fault == "token-key" else "name"] = "unrelated"
    elif fault == "database-path":
        secret = next(v["secret"] for v in pod["volumes"] if v["name"] == "database")
        secret["items"] = [{"key": "connection", "path": "elsewhere"}]
    elif fault == "signing-key":
        next(v for v in pod["volumes"] if v["name"] == "signing")["secret"]["secretName"] = "unrelated"
    elif fault == "probe":
        env["SIM_PLATFORM_ORCHESTRATOR_PROBE_PORT"]["value"] = "8081"
    elif fault == "probe-host":
        container["env"].append({"name": "SIM_PLATFORM_ORCHESTRATOR_PROBE_HOST", "value": "127.0.0.1"})
    elif fault == "account":
        pod["serviceAccountName"] = "sim-local-api"
    elif fault == "credentials":
        pod["automountServiceAccountToken"] = False
    elif fault in {"command", "args"}:
        container[fault] = ["--help"]
    elif fault == "proxy":
        next(m for m in container["volumeMounts"] if m["name"] == "proxy")["mountPath"] = "/elsewhere"
    elif fault == "container-user":
        container["securityContext"]["runAsUser"] = 999
    elif fault == "group":
        pod["securityContext"]["fsGroup"] = 999
    elif fault == "root":
        pod["securityContext"]["runAsUser"] = 0
        values["runtimeUser"] = 0
    with pytest.raises(pilot.PilotMismatch):
        pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")


def test_application_identity_and_secret_names_follow_site_values(sample):
    values, raw, servers = deepcopy(sample)
    values.update(runtimeUser=2000, runtimeGroup=3000, secrets={"access": "pilot-browser", "apiDatabase": "pilot-db"})
    rendered = list(yaml.safe_load_all(raw))
    databases = []
    for role in ("api", "orchestrator", "web"):
        pod = _pilot_pod(rendered, "Deployment", "sim-local-" + role)
        pod["securityContext"].update(runAsUser=2000, runAsGroup=3000, fsGroup=3000)
        if role != "web":
            databases.append(next(v["secret"] for v in pod["volumes"] if v["name"] == "database"))
        if role == "api":
            token = next(e for e in pod["containers"][0]["env"] if e["name"] == "SIM_PLATFORM_AUTH_TOKEN")
            token["valueFrom"]["secretKeyRef"]["name"] = "pilot-browser"
    api, controller = databases
    api["secretName"] = "pilot-db"
    pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")
    api["secretName"], controller["secretName"] = controller["secretName"], api["secretName"]
    with pytest.raises(pilot.PilotMismatch, match="credential"):
        pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")


@pytest.mark.parametrize("handler", ["cli.dataset_transfer", "dataset.import_inspected", "dataset.inspect", "dataset.preview"])
def test_final_values_and_render_cannot_omit_supported_worker_operations(sample, handler):
    values, raw, servers = deepcopy(sample)
    config = values["clusterConfiguration"]
    config["profiles"][0]["handlers"].remove(handler)
    rendered = list(yaml.safe_load_all(raw))
    resource, = (d for d in rendered if d["kind"] == "ConfigMap" and "cluster.json" in d["data"])
    resource["data"]["cluster.json"] = json.dumps(config)
    with pytest.raises(ValueError):
        pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")


def test_worker_role_cannot_be_replaced_even_if_bindings_and_render_agree(sample):
    values, raw, servers = deepcopy(sample)
    config = values["clusterConfiguration"]
    profile, = config["profiles"]
    config["input_staging_images"] = {profile["id"]: profile["image"]}
    profile["image"] = values["images"]["web"]
    values["releaseImageBindings"] = pilot.image_promotion.image_bindings(values)
    rendered = list(yaml.safe_load_all(raw))
    resource, = (d for d in rendered if d["kind"] == "ConfigMap" and "cluster.json" in d["data"])
    resource["data"]["cluster.json"] = json.dumps(config)
    with pytest.raises(ValueError, match="worker-data"):
        pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")


def test_initializer_can_use_only_the_same_control_image_as_the_pilot(sample):
    values, raw, servers = deepcopy(sample)
    config = values["clusterConfiguration"]
    profile, = config["profiles"]
    rendered = list(yaml.safe_load_all(raw))
    resource, = (d for d in rendered if d["kind"] == "ConfigMap" and "cluster.json" in d["data"])

    def inspect(image):
        config["input_staging_images"] = {profile["id"]: image}
        values["releaseImageBindings"] = pilot.image_promotion.image_bindings(values)
        resource["data"]["cluster.json"] = json.dumps(config)
        pilot.inspect(values, rendered, list(yaml.safe_load_all(servers)), phase="prepare")

    inspect(values["images"]["control"])
    other = values["images"]["control"].split("@")[0] + "@" + values["images"]["web"].split("@")[1]
    with pytest.raises(pilot.PilotMismatch, match="staging"):
        inspect(other)


def test_site_data_identifiers_can_be_supplied_without_changing_projections(sample):
    values, raw, servers = sample
    data = _data_for_phase(servers, "running")
    for role in pilot.DATA:
        for volume in _pilot_pod(data, "StatefulSet", role)["volumes"]:
            if "secret" in volume:
                volume["secret"]["secretName"] = "pilot-" + volume["name"] + "-" + role
            if "persistentVolumeClaim" in volume:
                volume["persistentVolumeClaim"]["claimName"] = "data-" + role
    result = pilot.inspect(values, list(yaml.safe_load_all(raw)), data, phase="running")
    assert result["site_verified"] is False


@pytest.mark.parametrize("remaining", ["volume", "both", "init-args", "password-file"])
def test_running_rejects_any_bootstrap_remainder(sample, remaining):
    values, rendered, raw = sample
    clean = _data_for_phase(raw, "running")

    def postgres(data):
        db = next(d for d in data if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "postgresql")
        return db["spec"]["template"]["spec"]

    pod, original = postgres(clean), postgres(_data_for_phase(raw, "initialize"))
    current, source = pod["containers"][0], original["containers"][0]
    if remaining in {"volume", "both"}:
        pod["volumes"].extend(v for v in original["volumes"] if v["name"] == "bootstrap")
        if remaining == "both":
            current["volumeMounts"].extend(m for m in source["volumeMounts"] if m["name"] == "bootstrap")
    else:
        name = "POSTGRES_PASSWORD_FILE" if remaining == "password-file" else "POSTGRES_INITDB_ARGS"
        current["env"].extend(e for e in source["env"] if e["name"] == name)
    with pytest.raises(pilot.PilotMismatch):
        pilot.inspect(values, list(yaml.safe_load_all(rendered)), clean, phase="running")


def test_manifest_reader_rejects_duplicate_fields_and_never_echoes_input(tmp_path, capsys):
    bad = b"kind: ConfigMap\nmetadata:\n  name: repeated\n  name: test-sentinel\n"
    args = _args(tmp_path, "prepare", {}, bad, b"")
    with pytest.raises(ValueError, match="mapping keys"):
        pilot._documents(*args[6:8])
    with pytest.raises(SystemExit) as exc:
        pilot.main(args)
    assert exc.value.code == 2 and "test-sentinel" not in capsys.readouterr().err
