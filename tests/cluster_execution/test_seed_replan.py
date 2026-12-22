"""Exercise the recovery command with the real CPU plan and only simulated registry, Helm and Kubernetes calls."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts.dev import cpu_pilot_qualification as cpu, image_promotion as flow, release_inventory as ledger
from scripts.dev import release_site, seed_replan as replan
from . import test_seed_recovery as offline, test_seed_release as initial


batch, stage, pilot, trial, seed = initial.batch, initial.stage, initial.pilot, initial.trial, initial.seed


def _pin(path):
    return sha256(path.read_bytes()).hexdigest()


def _render(values):
    docs = [json.loads(s) for s in offline._render(values).replace(b"station-", b"test-").split(b"\n---\n")]
    for row in docs[2:]:
        spec = row["spec"]
        template = spec["template"]
        container, = template["spec"]["containers"]
        name = container["name"]
        spec["selector"] = dict(matchLabels=dict(component=name))
        template["metadata"]["labels"] = dict(component=name)
        template["spec"].update(serviceAccountName="test-" + name, automountServiceAccountToken=name == "orchestrator")
        container.update(command=["run", name], resources=dict(requests=dict(cpu=1)), imagePullPolicy="IfNotPresent",
                         ports=[dict(name="http", containerPort=8080)],
                         readinessProbe=dict(httpGet=dict(path="/readyz", port="http"), periodSeconds=5))
        if name == "api":
            container["env"].append(dict(name="POD_IP", valueFrom=dict(fieldRef=dict(fieldPath="status.podIP"))))
    return "\n---\n".join(json.dumps(doc) for doc in docs) + "\n"


def _owner(row):
    meta = row["metadata"]
    return [dict(controller=True, kind=row["kind"], name=meta["name"], uid=meta["uid"])]


def _workloads(manifest, namespace="test-system"):
    """Build unprivileged simulated readbacks from either the tiny fixture or an offline chart render."""
    result = {}
    for row in yaml.safe_load_all(manifest):
        if not row or row["kind"] not in {"Deployment", "ConfigMap"}:
            continue
        meta = row["metadata"]
        name = meta["name"]
        meta.update(uid="uid-" + name)
        meta.setdefault("namespace", namespace)
        result[row["kind"].lower(), name] = row
        if row["kind"] != "Deployment":
            continue
        meta["generation"] = 3
        row["status"] = dict(observedGeneration=3, readyReplicas=1, updatedReplicas=1)
        template = row["spec"]["template"]
        spec = template["spec"]
        container, = spec["containers"]
        container.update(terminationMessagePath="/dev/termination-log", terminationMessagePolicy="File")
        for resources in container["resources"].values():
            resources["cpu"] = str(resources["cpu"])
        for volume in spec["volumes"]:
            if "configMap" in volume:
                volume["configMap"]["defaultMode"] = 420
        for port in container["ports"]:
            port["protocol"] = "TCP"
        for field in container.get("env", []):
            source = field.get("valueFrom", {})
            if "fieldRef" in source:
                source["fieldRef"]["apiVersion"] = "v1"
        for key in ("readinessProbe", "livenessProbe", "startupProbe"):
            if key in container:
                probe = container[key]
                probe["httpGet"]["scheme"] = "HTTP"
                probe.update(timeoutSeconds=1, successThreshold=1, failureThreshold=36 if key == "startupProbe" else 3)
        spec.update(restartPolicy="Always", dnsPolicy="ClusterFirst", schedulerName="default-scheduler",
                    serviceAccount=spec["serviceAccountName"])
        selector = ",".join(k + "=" + v for k, v in row["spec"]["selector"]["matchLabels"].items())
        replica = dict(kind="ReplicaSet", metadata=dict(name=name + "-rs", uid="rs-" + name, namespace=namespace,
                                                       ownerReferences=_owner(row)),
                       spec=dict(replicas=1, template=deepcopy(template)))
        replica["spec"]["template"]["metadata"]["labels"]["pod-template-hash"] = "ab12"
        result["replicasets", selector] = dict(items=[replica])
        pod = deepcopy(replica["spec"]["template"])
        pod["metadata"].update(name=name + "-pod", namespace=namespace, uid="pod-" + name,
                               ownerReferences=_owner(replica))
        spec = pod["spec"]
        spec.update(nodeName="cpu", enableServiceLinks=True)
        if spec["automountServiceAccountToken"]:
            token = "kube-api-access-abc12"
            spec["volumes"].append(dict(name=token, projected=dict(defaultMode=420, sources=[
                dict(serviceAccountToken=dict(expirationSeconds=3607, path="token")),
                dict(configMap=dict(name="kube-root-ca.crt", items=[dict(key="ca.crt", path="ca.crt")])),
                dict(downwardAPI=dict(items=[dict(path="namespace", fieldRef=dict(
                    apiVersion="v1", fieldPath="metadata.namespace"))])),
            ])))
            spec["containers"][0]["volumeMounts"].append(dict(
                name=token, mountPath="/var/run/secrets/kubernetes.io/serviceaccount", readOnly=True))
        pod["status"] = dict(phase="Running", containerStatuses=[dict(
            name=container["name"], ready=True, state=dict(running={}), imageID=container["image"])])
        result["pods", selector] = dict(items=[pod])
    return result


@pytest.mark.parametrize("fault", [None, "manifest", "deployment", "pod", "subpath", "root", "readonly"])
def test_first_formal_readback_keeps_the_actual_controller_mount(monkeypatch, fault):
    from types import SimpleNamespace

    data = offline._inputs()
    site = dict(data["site"], release="test", helm=["helm"], kubectl=["kubectl"])
    supplied, effective, _ = data["snapshots"]["r2"]
    supplied["controllerDataClaim"] = effective["controllerDataClaim"] = "pilot-data"
    manifest = _render(effective)
    objects = _workloads(manifest)
    pod = objects["pods", "component=orchestrator"]["items"][0]["spec"]
    volume = next(v for v in pod["volumes"] if v["name"] == "controller-data")
    process, = pod["containers"]
    if fault == "manifest":
        manifest = manifest.replace("pilot-data", "another-claim")
    elif fault == "deployment":
        deployment = objects["deployment", "test-orchestrator"]["spec"]["template"]["spec"]
        deployment["volumes"][-1]["persistentVolumeClaim"]["claimName"] = "another-claim"
    elif fault == "pod":
        volume["persistentVolumeClaim"]["claimName"] = "another-claim"
    elif fault == "subpath":
        next(m for m in process["volumeMounts"] if m["name"] == "controller-data")["subPath"] = "other"
    elif fault == "root":
        next(e for e in process["env"] if e["name"] == "SIM_PLATFORM_DATA")["value"] = "/state/platform"
    elif fault == "readonly":
        volume["persistentVolumeClaim"]["readOnly"] = True

    def read(command):
        if command[0] == "kubectl":
            return objects[command[4], command[-3]]
        if "status" in command:
            return dict(version=2, info=dict(status="deployed"))
        return effective if "--all" in command else supplied

    images = release_site.records(data["pending"])
    registry = SimpleNamespace(closure=lambda repo, digest: [digest],
                               manifest=lambda repo, tag: (images[repo.split("/")[-1]], None, b"{}"))
    monkeypatch.setattr(release_site, "command_json", read)
    monkeypatch.setattr(release_site, "verify_models", lambda *_: dict(protectedModels=0))
    monkeypatch.setattr(release_site.release_helm, "recovery_inputs", lambda *_: {"manifest": manifest})
    settings = offline.fingerprint(supplied), offline.fingerprint(supplied["clusterConfiguration"]), "pilot-data"
    if fault:
        with pytest.raises(ValueError, match="controller"):
            release_site.live_readback(site, data["pending"], registry, require_bindings=True, cpu_settings=settings)
    else:
        result = release_site.live_readback(site, data["pending"], registry, require_bindings=True, cpu_settings=settings)
        assert result["revision"] == "r2" and len(result["readyPods"]["orchestrator"]) == 1


def test_restored_runtime_matches_candidate_chart_before_accepting_live_defaults(tmp_path, monkeypatch):
    from functools import partial
    from types import SimpleNamespace

    data, (supplied, effective, manifest), _ = offline._chart_snapshots(tmp_path)
    site = data["site"]
    objects = _workloads(manifest, site["namespace"])
    kube = ["kubectl", "-n", site["namespace"]]

    def read(cmd):
        assert cmd[:4] == [*kube, "get"] and cmd[-2:] == ["-o", "json"]
        return objects[cmd[4], cmd[-3]]

    def closure(repo, digest):
        assert repo in {"sim-platform-build/control", "sim-platform-build/web"}
        assert supplied["images"][repo.split("/")[-1]].endswith(repo + "@" + digest)
        return [digest]

    registry = SimpleNamespace(closure=closure, manifest=lambda *args: (None, None, b"{}"))
    trial = SimpleNamespace(site=site, configs={key: "sha256:" + "f" * 64 for key in supplied["images"]})
    monkeypatch.setattr(release_site, "command_json", read)
    monkeypatch.setattr(release_site.release_helm, "recovery_inputs", lambda *_: {"manifest": manifest})

    def inspect():
        return release_site._chart_workloads(site, 3, effective, kube, registry, release_site.records(data["pending"]),
                                             candidate_check=partial(replan._workload, trial))

    observed, _ = inspect()
    assert set(observed) == {"api", "orchestrator", "web"}
    assert len({uid for uid, in observed.values()}) == 3
    web = next(obj["items"][0] for (kind, selector), obj in objects.items()
               if kind == "pods" and "component=web" in selector)
    web["spec"]["containers"][0]["readinessProbe"]["httpGet"]["path"] = "/different"
    with pytest.raises(ValueError, match="restored Pod template"):
        inspect()


class Restored:
    def __init__(self, seed):
        self.seed = seed
        seed.candidate_values.update(replicas=dict(api=1, orchestrator=1, web=1))
        seed.desired.update(replicas=deepcopy(seed.candidate_values["replicas"]))
        seed.defaults.update(clusterConfigMap="cpu-config")
        ledger.write(seed.values, seed.desired)
        self.snapshots = {}
        for n in (1, 2, 3):
            supplied = deepcopy(seed.desired if n == 2 else seed.candidate_values)
            supplied["releaseImageBindings"] = flow.image_bindings(supplied)
            effective = {**seed.defaults, **deepcopy(supplied)}
            self.snapshots[n] = [supplied, effective, _render(effective)]
        seed.manifest = self.snapshots[1][2].encode()
        seed.fail = "atomic"
        with pytest.raises(subprocess.CalledProcessError):
            seed.call()
        seed.fail = None
        assert seed.version == 3 and seed.upgrades == 1 and not seed.state.exists()
        self.copies = deepcopy(seed.formal.copies)
        self.history = [dict(revision=n, status=status, description="sensitive history")
                        for n, status in enumerate(("superseded", "failed", "deployed"), 1)]
        self.objects = _workloads(self.snapshots[3][2])
        self.plan = seed.path.with_name("formal-r4.json")
        ledger.write(self.plan, dict(seed.reviewed, revision="r4"))
        self.archive = seed.path.with_name(cpu.ARCHIVE)
        self.pins = ["--after-failed-cpu-pilot", _pin(seed.pending), _pin(seed.prepared)]
        self.options = [self.plan, "--from", "none", "--values", seed.values,
                        "--cpu-review", *seed.review, "--cpu-plan", *seed.cpu_plan]

    def observe(self, cmd):
        if cmd[0] == "kubectl":
            if cmd[2] == self.seed.site["qualificationNamespace"]:
                return self.seed.helm(cmd)
            assert cmd[:4] == ["kubectl", "-n", "test-system", "get"]
            return deepcopy(self.objects[cmd[4], cmd[-3]])
        assert cmd[:3] == ["helm", "-n", "test-system"]
        if cmd[3:] == ["history", "test", "-o", "json"]:
            return deepcopy(self.history)
        if cmd[3:6] == ["get", "values", "test"]:
            return deepcopy(self.snapshots[int(cmd[cmd.index("--revision") + 1])][int("--all" in cmd)])
        return self.seed.helm(cmd)

    def reserve(self):
        self.seed.run("reserve", *self.options, *self.pins)

    def unchanged(self):
        assert self.seed.upgrades == 1 and self.seed.sweeps == 0 and self.seed.formal.copies == self.copies
        assert _pin(self.seed.prepared) == self.pins[2] and not self.seed.state.exists()
        assert not self.seed.path.with_name("observed-r4.json").exists()


@pytest.fixture
def restored(seed, monkeypatch):
    station = Restored(seed)
    execute = subprocess.run

    def command(cmd, **kwargs):
        if cmd[:6] == ["helm", "-n", "test-system", "get", "manifest", "test"]:
            assert cmd[6] == "--revision"
            return subprocess.CompletedProcess(cmd, 0, station.snapshots[int(cmd[7])][2].encode())
        return execute(cmd, **kwargs)

    monkeypatch.setattr(flow, "command_json", station.observe)
    monkeypatch.setattr(release_site, "command_json", station.observe)
    monkeypatch.setattr(subprocess, "run", command)
    return station


def test_explicit_replan_archives_exact_bytes_and_requires_separate_prepare(restored, capsys):
    site = restored
    seed = site.seed
    for index, path in enumerate((seed.pending, seed.prepared), 1):
        path.write_bytes(path.read_bytes() + b" \n")
        site.pins[index] = _pin(path)
    original = seed.pending.read_bytes()
    overlay = seed.prepared.read_bytes()
    proofs = {seed.proof(role): _pin(seed.proof(role)) for role in seed.receipts}
    capsys.readouterr()
    site.reserve()
    journal = ledger.read(seed.pending)
    assert journal["current"]["revision"] == "r4" and journal["rollback"] is None
    assert journal["qualificationOnly"] is True and "preparedBindingsDigest" not in journal
    assert journal[cpu.RECOVERY] == _pin(site.archive)
    record = ledger.read(site.archive)
    assert record["pending_json"].encode() == original and record["overlay_json"].encode() == overlay
    assert record["observed"]["revisions"]["r1"] == json.loads(original)[cpu.SEED]
    assert journal[cpu.SEED] == record["observed"]["revisions"]["r3"] != json.loads(original)[cpu.SEED]
    assert all(_pin(path) == pin for path, pin in proofs.items())
    assert "sensitive history" not in site.archive.read_text()
    report = json.loads(capsys.readouterr().out)
    assert report["next"] == "prepare" and not any(report[k] for k in ("published", "confirmed", "deployed"))
    for action in ("promote", "reserve"):
        with pytest.raises(ValueError, match="prepare"):
            seed.run(action, *site.options)
    with pytest.raises(ValueError, match="Prepare"):
        seed.run("confirm", "r4")
    site.unchanged()
    seed.run("prepare", *site.options)
    assert ledger.read(seed.pending)["preparedBindingsDigest"] == flow.bindings_digest("r4", json.loads(overlay))
    assert seed.prepared.read_bytes() == overlay
    assert seed.upgrades == 1 and not seed.state.exists()
    seed.run("promote", *site.options)
    assert seed.upgrades == 2 and seed.sweeps == 1 and not seed.pending.exists()
    assert ledger.read(seed.state)["current"] == journal["current"]
    assert ledger.read(seed.path.with_name("observed-r4.json"))[cpu.RECOVERY] == _pin(site.archive)
    assert ledger.read(site.archive) == record


def test_replan_is_explicit_reserve_only_and_uses_the_original_pins(restored):
    site = restored
    seed = site.seed
    options = site.options
    for command in ("prepare", "promote", "confirm", "withdraw"):
        with pytest.raises(SystemExit):
            seed.run(command, *(options if command in {"prepare", "promote"} else ["r4"]), *site.pins)
    for args in ([*options, *site.pins, *site.pins], [*options, *site.pins, "--plan-sha256", _pin(site.plan)],
                 [*options[:2], "r2", *options[3:], *site.pins], [*options[:-3], *site.pins],
                 [*options, *site.pins[:-1], "a" * 64], [*options, site.pins[0], "b" * 64, site.pins[-1]],
                 [*options, *site.pins[:-1], "short"], [seed.plan, *options[1:], *site.pins]):
        with pytest.raises(ValueError):
            seed.run("reserve", *args)
    for path in (Path(seed.review[0]), Path(seed.cpu_plan[0])):
        raw = path.read_bytes()
        path.write_bytes(raw + b" ")
        with pytest.raises(ValueError):
            site.reserve()
        path.write_bytes(raw)
    assert not site.archive.exists() and _pin(seed.pending) == site.pins[1]
    site.unchanged()


def test_replan_rejects_rehashed_unprepared_legacy_and_unrelated_journals(restored):
    site = restored
    seed = site.seed
    original = ledger.read(seed.pending)
    for edit in (lambda d: d.pop(cpu.SEED), lambda d: d.pop(cpu.GROUP), lambda d: d.pop("preparedBindingsDigest"),
                 lambda d: d.update(qualificationOnly=True), lambda d: d.update(rollbackTarget="r1"),
                 lambda d: d.update({cpu.INPUTS: "f" * 64}), lambda d: d.update({cpu.SEED: "e" * 64}),
                 lambda d: d["current"]["images"]["control"].update(source_commit="e" * 40)):
        pending = deepcopy(original)
        edit(pending)
        ledger.write(seed.pending, pending)
        site.pins[1] = _pin(seed.pending)
        with pytest.raises(ValueError):
            site.reserve()
        assert _pin(seed.pending) == site.pins[1] and not site.archive.exists()
    site.unchanged()


def test_files_and_commit_source_must_still_match_the_original_site(restored):
    site = restored
    seed = site.seed
    for path, patch in ((seed.values, dict(extra=True)), (site.plan, dict(extra=True)), (seed.path, dict(release="other")),
                        (seed.proof("control"), dict(jobUID="other")),
                        (flow._candidate_path(seed.site, ledger.read(seed.receipts["web"])), dict(staged=0))):
        raw = path.read_bytes()
        ledger.write(path, {**ledger.read(path), **patch})
        with pytest.raises(ValueError):
            site.reserve()
        path.write_bytes(raw)
    record = seed.proof("worker-data")
    record.rename(record.with_suffix(".missing"))
    with pytest.raises(FileNotFoundError):
        site.reserve()
    assert _pin(seed.pending) == site.pins[1] and not site.archive.exists()
    site.unchanged()


def test_recovery_rechecks_all_helm_revisions_registry_tags_and_qualification_jobs(restored):
    site = restored
    seed = site.seed
    for mapping, key, replacement in (
        (site.history[1], "status", "superseded"), (site.history[2], "revision", 4),
        (site.snapshots[1][1], "serverDefault", 9), (site.snapshots[2][0], "replicas", {"web": 1}),
        (site.snapshots[3], 2, site.snapshots[3][2] + "\n"),
        (seed.jobs["control"][1]["items"][0]["metadata"], "uid", "substitute"),
        (seed.candidate.index, ("sim-platform-build/web", flow.candidate_tag(ledger.read(seed.receipts["web"]))),
         ("sha256:" + "a" * 64, "", b"{}")),
        (seed.formal.index, ("sim-platform/web", "r2"), None),
    ):
        old = mapping[key]
        mapping[key] = replacement
        with pytest.raises(ValueError):
            site.reserve()
        mapping[key] = old
    # An existing tag blocks re-reservation even when the digest is unchanged.
    seed.formal.index["sim-platform/control", "r4"] = seed.formal.index["sim-platform/control", "r2"]
    with pytest.raises(ValueError):
        site.reserve()
    assert _pin(seed.pending) == site.pins[1] and not site.archive.exists()
    site.unchanged()


def test_live_restored_configuration_template_pod_and_owner_must_match(restored):
    site = restored
    seed = site.seed
    objects = site.objects
    pod = objects["pods", "component=api"]["items"][0]
    controller = objects["pods", "component=orchestrator"]["items"][0]
    deployment = objects["deployment", "test-api"]
    replica = objects["replicasets", "component=api"]["items"][0]
    for mapping, key, replacement in (
        (objects["configmap", "cpu-config"], "data", {"cluster.json": "{}"}),
        (objects["configmap", "test-web-proxy"], "data", {"proxy": "other"}),
        (pod["metadata"]["ownerReferences"][0], "uid", "unknown-rs"),
        (replica["metadata"]["ownerReferences"][0], "uid", "unknown-deployment"),
        (pod["status"]["containerStatuses"][0], "imageID", "other.invalid/" + pod["spec"]["containers"][0]["image"]),
        (controller["spec"]["volumes"][-1]["projected"], "sources", []),
        (pod["spec"], "containers", pod["spec"]["containers"] * 2),
        (pod["status"], "phase", "Failed"),
        (deployment["spec"]["template"]["spec"]["containers"][0], "command", ["skip"]),
        (replica["spec"]["template"]["spec"]["containers"][0], "command", ["skip"]),
        (pod["spec"]["containers"][0], "command", ["skip"]),
        (pod["spec"]["containers"][0]["readinessProbe"], "failureThreshold", 10),
        (pod["spec"]["containers"][0]["resources"]["requests"], "cpu", "2"),
        (pod["metadata"]["annotations"], "checksum/cluster-config", "b" * 64),
    ):
        old = mapping[key]
        mapping[key] = replacement
        with pytest.raises(ValueError):
            site.reserve()
        mapping[key] = old
    assert _pin(seed.pending) == site.pins[1] and not site.archive.exists()
    site.unchanged()


def test_archive_conflict_or_existing_release_must_not_be_replaced(restored):
    site = restored
    seed = site.seed
    site.archive.write_text("not the same release")
    with pytest.raises(ValueError, match="Conflicting"):
        site.reserve()
    assert site.archive.read_text() == "not the same release"
    other = site.archive.with_name("observed-r4.json")
    site.archive.rename(other)
    with pytest.raises(ValueError, match="existing release"):
        site.reserve()
    assert other.read_text() == "not the same release" and not site.archive.exists()
    assert _pin(seed.pending) == site.pins[1] and seed.formal.copies == site.copies


@pytest.mark.parametrize("change", ["history", "site", "pending", "proof", "tag", "pod", "plan"])
def test_concurrent_changes_after_archival_preserve_the_previous_journal(restored, change, monkeypatch):
    site = restored
    seed = site.seed
    install = replan.main_release._install
    original = seed.pending.read_bytes()

    def interrupt(path, record):
        token = install(path, record)
        if change == "history":
            site.history[1]["description"] = "new history"
        elif change == "tag":
            seed.formal.index["sim-platform/web", "r4"] = seed.formal.index["sim-platform/web", "r2"]
        elif change == "pod":
            site.objects["pods", "component=web"]["items"][0]["metadata"]["uid"] = "new"
        else:
            target = {"site": seed.path, "plan": site.plan, "pending": seed.pending, "proof": seed.proof("web")}[change]
            target.write_bytes(target.read_bytes() + b" ")
        return token

    monkeypatch.setattr(replan.main_release, "_install", interrupt)
    with pytest.raises(ValueError):
        site.reserve()
    assert seed.pending.read_bytes() == original + (b" " if change == "pending" else b"")
    assert ledger.read(site.archive)["pending_json"].encode() == original
    site.unchanged()


def test_archive_before_journal_and_lost_response_are_idempotent(restored, monkeypatch):
    site = restored
    seed = site.seed
    write = ledger.write

    def interrupted(path, journal):
        assert path == seed.pending and ledger.read(site.archive)["pending_sha256"] == site.pins[1]
        raise OSError("interrupted before journal")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "write", interrupted)
        with pytest.raises(OSError, match="before journal"):
            site.reserve()
    assert _pin(seed.pending) == site.pins[1]
    archived = site.archive.stat().st_ino
    with pytest.raises(ValueError):
        seed.run("prepare", *site.options)

    def lost_response(path, journal):
        write(path, journal)
        raise OSError("response lost")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "write", lost_response)
        with pytest.raises(OSError, match="response lost"):
            site.reserve()
    journal = seed.pending.stat().st_ino
    site.reserve()
    assert journal == seed.pending.stat().st_ino and archived == site.archive.stat().st_ino
    site.unchanged()
    site.archive.write_bytes(site.archive.read_bytes() + b" ")
    for fn in (site.reserve, lambda: seed.run("prepare", *site.options)):
        with pytest.raises(ValueError):
            fn()
    site.unchanged()


def test_r4_failure_cannot_start_another_replan(restored):
    site = restored
    seed = site.seed
    site.reserve()
    archive = _pin(site.archive)
    seed.run("prepare", *site.options)
    seed.fail = "atomic"
    site.snapshots[5] = deepcopy(site.snapshots[3])
    with pytest.raises(subprocess.CalledProcessError):
        seed.run("promote", *site.options)
    assert seed.version == 5 and not seed.state.exists()
    copies = deepcopy(seed.formal.copies)
    site.pins[1:] = [_pin(seed.pending), _pin(seed.prepared)]
    for action in (site.reserve, lambda: seed.run("prepare", *site.options), lambda: seed.run("withdraw", "r4")):
        with pytest.raises(ValueError):
            action()
    ledger.write(site.plan, dict(seed.reviewed, revision="r6"))
    with pytest.raises(ValueError):
        site.reserve()
    assert _pin(site.archive) == archive and _pin(seed.pending) == site.pins[1] and _pin(seed.prepared) == site.pins[2]
    assert seed.upgrades == 2 and not seed.sweeps and seed.formal.copies == copies


def test_prepare_and_separate_confirmation_reopen_the_pinned_files(restored, monkeypatch):
    site = restored
    seed = site.seed
    site.reserve()
    journal = _pin(seed.pending)
    original = seed.prepared.read_bytes()
    seed.prepared.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="changed"):
        seed.run("prepare", *site.options)
    seed.prepared.write_bytes(original)
    pod = site.objects["pods", "component=web"]["items"][0]
    uid = pod["metadata"]["uid"]
    pod["metadata"]["uid"] = "recreated"
    with pytest.raises(ValueError, match="restored CPU"):
        seed.run("prepare", *site.options)
    pod["metadata"]["uid"] = uid
    assert _pin(seed.pending) == journal
    site.unchanged()
    seed.run("prepare", *site.options)
    seed.fail = "after"
    with pytest.raises(subprocess.CalledProcessError):
        seed.run("promote", *site.options)
    assert seed.version == 4 and not seed.state.exists()
    prior = site.archive.read_bytes()

    def replace(*args, **kwargs):
        site.archive.write_bytes(prior + b" ")
        return seed.readback(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(flow, "live_readback", replace)
        with pytest.raises(ValueError, match="changed"):
            seed.run("confirm", "r4")
    assert seed.pending.exists() and not seed.state.exists()
    site.archive.write_bytes(prior)
    seed.run("confirm", "r4")
    assert seed.upgrades == 2 and not seed.pending.exists() and ledger.read(seed.state)["current"]["revision"] == "r4"


def test_interrupted_copy_requires_finishing_prepare_explicitly(restored, monkeypatch):
    site = restored
    seed = site.seed
    site.reserve()
    copy = seed.formal.copy

    def interrupted(*args, **kwargs):
        if len(seed.formal.copies) > len(site.copies):
            raise OSError("second copy")
        return copy(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(seed.formal, "copy", interrupted)
        with pytest.raises(OSError, match="second copy"):
            seed.run("prepare", *site.options)
    journal = _pin(seed.pending)
    assert "preparedBindingsDigest" in ledger.read(seed.pending)
    with pytest.raises(ValueError, match="prepare"):
        seed.run("promote", *site.options)
    assert seed.upgrades == 1 and len(seed.formal.copies) == len(site.copies) + 1 and _pin(seed.pending) == journal
    seed.run("prepare", *site.options)
    assert all(("sim-platform/" + role, "r4") in seed.formal.index for role in seed.receipts)
    seed.run("promote", *site.options)
    assert seed.upgrades == 2 and ledger.read(seed.state)["current"]["revision"] == "r4"
