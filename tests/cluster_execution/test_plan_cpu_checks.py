"""Use actual offline pilot evidence and synthetic Kubernetes observations. Nothing is submitted."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import yaml

from scripts.dev import pilot_image_checks, plan_cpu_checks as checks, release_site, review_cpu_pilot
from . import test_cpu_pilot_review as initial


batch, stage, pilot = initial.batch, initial.stage, initial.pilot
ROLES = review_cpu_pilot.ROLES
PULL = "candidate.invalid:5001"
NAMESPACE = "cpu-checks"
TOKEN = checks.image_promotion.QUALIFICATION_PLAN


def save(path, data):
    raw = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
    path.write_bytes(raw)
    return str(path), sha256(raw).hexdigest()


def _inputs(pilot, tmp_path):
    report = review_cpu_pilot.review(**pilot)
    args = dict(review=save(tmp_path / "review.json", report), plan=save(tmp_path / "plan.json", report["plan"]),
                candidate_pull=PULL, namespace=NAMESPACE)
    return report, args


@pytest.fixture
def reviewed(pilot, tmp_path, monkeypatch):
    report, args = _inputs(pilot, tmp_path)
    run = subprocess.run

    def local_git(cmd, **options):
        assert cmd[0] == "git" and options["env"]["GIT_ALLOW_PROTOCOL"] == ""
        assert options["env"]["GIT_NO_LAZY_FETCH"] == "1"
        return run(cmd, **options)

    def forbidden(*args, **kwargs):
        pytest.fail("No live site, registry, candidate store or Docker calls")

    monkeypatch.setattr(subprocess, "run", local_git)
    monkeypatch.setattr(checks.image_promotion, "client", forbidden)
    monkeypatch.setattr(checks.image_promotion, "command_json", forbidden)
    monkeypatch.setattr(review_cpu_pilot.candidates, "review", forbidden)
    monkeypatch.setattr(checks.release.build, "ROOT", pilot["root"])
    return report, args


def cli(capsys, review, plan, candidate_pull, namespace, replay=(), *, reject=False, endpoints=(), claim=None):
    args = ["--review", *review, "--plan", *plan, "--candidate-pull", candidate_pull, "--namespace", namespace]
    if claim is not None:
        args.extend(["--controller-data-claim", claim])
    for row in endpoints:
        args.extend(["--workstation-api", *row])
    for row in replay:
        args.extend(["--replay", *row])
    if reject:
        with pytest.raises(SystemExit) as exc:
            checks.main(args)
        assert exc.value.code == 2 and not capsys.readouterr().out
        return
    assert checks.main(args) == 0
    return json.loads(capsys.readouterr().out)


KUBE = Path(__file__).resolve().parents[2] / "config/kubernetes"


def test_job_name_changes_with_immutable_template_and_review(monkeypatch):
    args = ["worker-data", PULL + "/sim-platform-build/worker-data@sha256:" + "1" * 64, NAMESPACE,
            "a" * 64, "b" * 64]

    def name():
        return checks._job(*args)["metadata"]["name"]

    baseline = name()
    assert name() == baseline and release_site.LABEL.fullmatch(baseline)
    with monkeypatch.context() as patch:
        previous = pilot_image_checks.command(args[0])
        patch.setattr(pilot_image_checks, "command", lambda role: [*previous, "changed"])
        assert name() != baseline
    for index, replacement in [(1, args[1].replace(PULL, "other.invalid:5001")), (3, "c" * 64), (4, "d" * 64)]:
        old, args[index] = args[index], replacement
        assert name() != baseline
        args[index] = old


def test_workstation_example_matches_pilot_jobs_data_services_and_pool(reviewed, capsys):
    from scripts.dev.configure_cluster_pools import capacity_plan, sizing_profiles

    _, args = reviewed
    endpoints = [("192.0.2.25", "6443"), ("2001:db8::10", "6443")]
    result = cli(capsys, **args, endpoints=endpoints)
    assert result == cli(capsys, **args, endpoints=endpoints[::-1])
    seed = result["workstation"]
    assert (seed["namespace"], seed["release"]) == ("sim-local-system", "sim-local")
    assert not seed["rendered"] and not seed["site_verified"] and not result["qualified"]
    raw = (KUBE / "workstation-cpu.example.json").read_bytes()
    assert seed["template_sha256"] == sha256(raw).hexdigest()
    assert not json.loads(raw)["networkPolicy"]["kubernetesPeers"]
    values = seed["values"]
    assert not {"secrets", "controllerDataClaim", "ingress", "allowHttpObjectStore"} & values.keys()
    assert values["replicas"] == {"web": 1, "api": 1, "orchestrator": 1}
    refs = {role: job["spec"]["template"]["spec"]["containers"][0]["image"] for role, job in result["jobs"].items()}
    assert values["releaseImageBindings"] == {"images/web": refs["web"], "images/control": refs["control"],
                                             "profile/cpu-data": refs["worker-data"]}
    config = values["clusterConfiguration"]
    assert config["namespace"] == "sim-local-jobs" and not config["volumes"] and config["dispatch_workers"] == 1
    callback = urlsplit(config["callback_url"])
    assert callback.hostname == f'{seed["release"]}-callbacks.{seed["namespace"]}.svc'
    assert {callback.hostname, "sim-k3s.localhost"} <= set(values["allowedHosts"].split(","))
    policy = values["networkPolicy"]
    assert policy["enabled"] and policy["kubernetesPort"] == 6443
    assert policy["kubernetesPeers"] == [{"ipBlock": {"cidr": "192.0.2.25/32"}}, {"ipBlock": {"cidr": "2001:db8::10/128"}}]
    data = yaml.safe_load_all((KUBE / "workstation-data.example.yaml").read_text())
    services = {o["metadata"]["name"]: o for o in data if o["kind"] == "Service"}
    for prefix, name in (("database", "postgresql"), ("object", "seaweedfs")):
        service = services[name]
        peer, = policy[prefix + "Peers"]
        assert peer["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": service["metadata"]["namespace"]}
        assert peer["podSelector"]["matchLabels"] == service["spec"]["selector"]
        assert policy[prefix + "Port"] == service["spec"]["ports"][0]["port"]
    profiles, scope = sizing_profiles(values, offline=True)
    profile, = profiles
    assert scope == "cluster-configuration" and profile.sha256 == seed["worker_profile_sha256"]
    assert set(profile.handlers) == {"cli.dataset_transfer", "dataset.import_inspected", "dataset.inspect", "dataset.preview"}
    assert profile.image == refs["worker-data"]
    node = {"metadata": {"name": "one", "uid": "node", "labels": {"kubernetes.io/os": "linux",
            "kubernetes.io/arch": "amd64", "execution.sim-platform.io/pool": "local"}},
            "status": {"conditions": [{"type": "Ready", "status": "True"}],
                       "allocatable": {"cpu": "16", "memory": "64Gi", "ephemeral-storage": "64Gi", "pods": "100"}}}
    assert capacity_plan([node], profiles, 4, 8192, values=values)["active_capacity"] == {"cpu": 1, "gpu": 0}
    node["metadata"]["labels"]["kubernetes.io/arch"] = "arm64"
    assert capacity_plan([node], profiles, 4, 8192, values=values)["active_capacity"]["cpu"] == 0


@pytest.mark.parametrize("python, staging, valid", [
    ("python", None, True), ("/app/.venv/bin/python", None, True), ("python3", "worker-data", True),
    ("/app/.venv/bin/python3.10", "control", True), ("/missing/python", None, False),
    ("/usr/local/bin/python", "worker-data", False), ("python", "web", False),
])
def test_pilot_checks_the_python_used_by_both_dataset_containers(python, staging, valid):
    from local_platform.cluster_execution.configuration import ClusterConfiguration
    from scripts.dev.gpu_pair_records import _pod_specification

    config = json.loads((KUBE / "workstation-cpu.example.json").read_bytes())["clusterConfiguration"]
    images = {role: f"{PULL}/sim-platform-build/{role}@sha256:" + str(i) * 64 for i, role in enumerate(ROLES)}
    profile, = config["profiles"]
    profile.update(image=images["worker-data"], command=[python, "-m", "local_platform.cluster_pod"])
    if staging:
        config["input_staging_images"] = {profile["id"]: images[staging]}
    site = ClusterConfiguration.from_dict(config)
    pod = _pod_specification(site.profiles[profile["id"]], site=site)
    worker, = pod["containers"]
    init, = pod["initContainers"]
    assert worker["command"] == profile["command"]
    assert init["image"] == images[staging or "worker-data"]
    assert init["command"] == [
        "python" if staging else python, "-m", "local_platform.cluster_execution.artifact_store.worker_io",
    ]
    if valid:
        assert checks.pilot_worker(config).sha256 == site.profiles[profile["id"]].sha256
    else:
        with pytest.raises(ValueError, match="Python"):
            checks.pilot_worker(config)


def test_storage_ready_draft_binds_claim_and_chart_defaults_without_granting_admission(reviewed, capsys):
    from scripts.dev.plan_workstation_storage import workspace

    _, args = reviewed
    endpoints = [("192.0.2.1", "6443")]
    result = cli(capsys, **args, endpoints=endpoints, claim="pilot-controller")
    seed = result["workstation"]
    values = seed["values"]
    defaults = (KUBE / "chart/values.yaml").read_bytes()
    assert seed["chart_defaults_sha256"] == sha256(defaults).hexdigest()
    assert values["resources"] == yaml.safe_load(defaults)["resources"]
    assert values["controllerDataClaim"] == "pilot-controller"
    assert seed["ephemeral_bytes"] == workspace(values)
    assert seed["ephemeral_bytes"]["worker_budget"] == 8 * 2**30
    assert not seed["site_verified"] and not result["approved"] and not result["submitted"]
    assert "secrets" not in values and "ingress" not in values
    cli(capsys, **args, claim="pilot-controller", reject=True)
    for claim in ("", "/volumes/active", "wrong namespace", "a" * 64):
        cli(capsys, **args, endpoints=endpoints, claim=claim, reject=True)


def test_pilot_and_restore_plans_need_only_yaml_without_postgres(pilot, tmp_path):
    """Run the offline CLIs with only the project and PyYAML visible outside the standard library."""
    _, args = _inputs(pilot, tmp_path)
    (tmp_path / "yaml").symlink_to(Path(yaml.__file__).parent, target_is_directory=True)

    def run(code, *options):
        setup = "import sys\nfrom pathlib import Path\nsys.path.extend([sys.argv.pop(1), str(Path.cwd())])\n"
        result = subprocess.run([sys.executable, "-ISB", "-c", setup + code, KUBE.parents[1], *options],
                                cwd=tmp_path, text=True, capture_output=True, timeout=20)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    draft = run("""
from scripts.dev import plan_cpu_checks as checks
checks.release.build.ROOT = Path(sys.argv.pop(1))
raise SystemExit(checks.main())
""", pilot["root"], "--review", *args["review"], "--plan", *args["plan"], "--candidate-pull", PULL,
                "--namespace", NAMESPACE, "--workstation-api", "192.0.2.1", "6443", "--controller-data-claim", "trial")
    save(tmp_path / "values", draft["workstation"]["values"])
    layout = json.loads((KUBE / "workstation-storage.example.json").read_bytes())
    for volume in layout["volumes"].values():
        volume["uuid"] = str(uuid4())
    save(tmp_path / "layout", layout)
    capacity = """
from scripts.dev import plan_workstation_storage as plan
plan.inspect_mount = lambda path, uuid, stop, warn: dict(uuid=uuid, device=uuid, source=uuid, available_bytes=2**42)
plan.physical_disks = lambda device: {device}
raise SystemExit(plan.main())
"""
    options = ["--values", "values", "--layout", "layout"]
    empty = run(capacity, *options, "--empty")
    assert empty["within_budget"] and empty["ephemeral_bytes"] == draft["workstation"]["ephemeral_bytes"]

    source, vault = tmp_path / "source", tmp_path / "vault"
    (source / "runs").mkdir(parents=True)
    (source / "runs" / "sample").write_bytes(b"abc")
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db, db:
        db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO sample VALUES(1)")
    snapshot = run("from local_platform.migration.__main__ import main\nmain()", "snapshot", "--source", source,
                   "--vault", vault)
    restore = run(capacity, *options, "--vault", vault)
    assert restore["within_budget"] and restore["snapshot_sha256"] == snapshot["snapshot_sha256"]
    assert restore["files"]["controller_bytes"] == restore["files"]["object_bytes"] == 3
    pin = snapshot["snapshot_sha256"]
    comparison = run("from scripts.dev.compare_migration_snapshots import main\nraise SystemExit(main())",
                     "--before", vault, "--before-digest", pin, "--after", vault, "--after-digest", pin)
    assert comparison["same_snapshot"] and comparison["before"]["rows"] == 1


def test_workstation_rejects_ambiguous_api_targets_and_shared_namespaces(reviewed, capsys):
    _, args = reviewed
    first = ("192.0.2.1", "443")
    for invalid in ("::", "::1", "127.0.0.1", "0.0.0.0/0", "192.0.2.25/32", "fe80::1%eth0",
                    "::ffff:127.0.0.1", "224.0.0.1", "https://control.invalid"):
        with pytest.raises(ValueError):
            checks._api_targets([(invalid, "443")])
    for rows in ([first, first], [first, ("192.0.2.2", "6443")], [("192.0.2.2", "65536")]):
        cli(capsys, **args, endpoints=rows, reject=True)
    for namespace in ("sim-local-system", "sim-local-data", "sim-local-jobs", "kube-system", "default"):
        cli(capsys, **{**args, "namespace": namespace}, endpoints=[first], reject=True)


@pytest.mark.skipif(not shutil.which("helm"), reason="Rendering the exact workstation values requires Helm")
@pytest.mark.parametrize("claim", [None, "pilot-controller"])
def test_workstation_seed_renders_the_pinned_configuration(pilot, tmp_path, claim):
    _, args = _inputs(pilot, tmp_path)
    seed = checks.draft(pilot["root"], **args, workstation_api=[("192.0.2.1", "6443")],
                        controller_data_claim=claim)["workstation"]
    path, _ = save(tmp_path / "seed.json", seed["values"])
    result = subprocess.run(["helm", "template", seed["release"], str(KUBE / "chart"), "-n", seed["namespace"],
                             "-f", path], text=True, capture_output=True, check=True)
    items = {(o["kind"], o["metadata"]["name"]): o for o in yaml.safe_load_all(result.stdout)}
    assert json.loads(items["ConfigMap", "sim-platform-cluster-config"]["data"]["cluster.json"]) == (
        seed["values"]["clusterConfiguration"]
    )
    assert items["ResourceQuota", "sim-local-namespace"]["metadata"]["namespace"] == "sim-local-jobs"
    assert all(kind != "Ingress" for kind, name in items)
    for role in ("api", "web", "orchestrator"):
        pod = items["Deployment", "sim-local-" + role]["spec"]["template"]["spec"]
        volumes = {v["name"]: v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"]
                   if "persistentVolumeClaim" in v}
        expected = {"controller-data": claim} if claim and role == "orchestrator" else {}
        assert volumes == expected
        if claim:
            assert pod["containers"][0]["resources"] == seed["values"]["resources"][role]
        if expected:
            assert {"name": "controller-data", "mountPath": "/var/lib/sim-platform", "subPath": "platform"} in (
                pod["containers"][0]["volumeMounts"]
            )


def test_only_three_unsubmitted_nonroot_jobs_from_reviewed_initial_release(reviewed, tmp_path, capsys):
    report, args = reviewed
    before = set(tmp_path.iterdir())
    result = cli(capsys, **args)
    assert result == cli(capsys, **args) and set(tmp_path.iterdir()) == before
    assert result["status"] == "review-required" and result["replayed"] == []
    assert "workstation" not in result
    assert result["plan_sha256"] == args["plan"][1] != report["plan_fingerprint"]
    assert result["review_sha256"] == args["review"][1]
    assert sorted(result["jobs"]) == list(ROLES)
    for role, job in result["jobs"].items():
        assert (job["apiVersion"], job["kind"]) == ("batch/v1", "Job")
        assert "status" not in job and "uid" not in job["metadata"]
        assert job["metadata"]["namespace"] == NAMESPACE and job["metadata"]["labels"][checks.ROLE] == role
        spec = job["spec"]
        assert spec["backoffLimit"] == 0 and spec["activeDeadlineSeconds"] > 0
        for entry in (job, spec["template"]):
            assert entry["metadata"]["annotations"][TOKEN] == args["plan"][1]
            assert checks.image_promotion.QUALIFICATION_STAGE not in entry["metadata"]["annotations"]
        pod = spec["template"]["spec"]
        assert pod["restartPolicy"] == "Never" and pod["automountServiceAccountToken"] is False
        assert pod["securityContext"]["runAsNonRoot"] and pod["securityContext"]["runAsUser"] > 0
        assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        assert pod["volumes"] == [{"name": "scratch", "emptyDir": {"sizeLimit": "64Mi"}}]
        container, = pod["containers"]
        assert container["image"] == f"{PULL}/sim-platform-build/{role}@" + report["plan"]["images"][role]
        assert container["command"] + container["args"] == pilot_image_checks.command(role)
        assert container["securityContext"]["allowPrivilegeEscalation"] is False
        assert container["securityContext"]["readOnlyRootFilesystem"] is True
        assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
        assert {"memory", "cpu"} <= container["resources"]["limits"].keys()
        assert container["volumeMounts"] == [{"name": "scratch", "mountPath": "/tmp"}]
        assert not {"env", "envFrom", "lifecycle"} & container.keys()


@pytest.mark.parametrize("target", [
    "http://candidate.invalid", "user@candidate.invalid", "candidate.invalid/repo", "invalid",
    "candidate.invalid:", "candidate.invalid:0", "candidate.invalid:65536", "127.0.0.300:5000",
    "candidate.invalid\n", "bad..name:5000", "a" * 64 + ".invalid",
])
def test_ambiguous_registry_is_not_a_candidate_authority(target):
    with pytest.raises(ValueError):
        release_site.qualification_target(target, NAMESPACE, review_cpu_pilot.ROLES)


def test_distinct_file_hashes_complete_oci_and_verified_r1_are_required(reviewed, tmp_path, capsys):
    report, args = reviewed

    def reject(**change):
        cli(capsys, **{**args, **change}, reject=True)

    reject(plan=(args["plan"][0], report["plan_fingerprint"]))
    reject(review=(args["review"][0], args["plan"][1]))
    reject(namespace="wrong.namespace")
    reject(namespace="a" * 64)
    reject(namespace="not-valid-")
    reject(plan=save(tmp_path / "other", dict(report["plan"], revision="r2")))
    for path, value in [
        ("qualified", True), ("deployed", 0), ("approved", True), ("status", "accepted"),
        ("oci.diff_ids_checked", False), ("oci.deleted", True),
        ("oci.layer_digests_checked", False), ("oci.images", {}), ("evidence.receipts", {}),
        ("evidence.receipts.control.sealed_sha256", "a" * 64), ("source_commit", "a" * 40),
        ("plan_fingerprint", "f" * 64), ("plan.revision", "r2"), ("plan.images.web", "sha256:" + "1" * 64),
        ("plan.rebuild.state_sha256", "f" * 64), ("plan.rebuild.builds", {}),
    ]:
        copy = deepcopy(report)
        *fields, key = path.split(".")
        target = copy
        for name in fields:
            target = target[name]
        target[key] = value
        if path.startswith("plan."):
            copy["plan_fingerprint"] = checks.release.fingerprint(copy["plan"])
        reject(review=save(tmp_path / "changed", copy), plan=save(tmp_path / "other", copy["plan"]))
    plan = deepcopy(report["plan"])
    plan["rebuild"]["state_sha256"] = "a" * 64
    reject(review=save(tmp_path / "changed", dict(report, plan=plan)))


def observe(job, config):
    job = deepcopy(job)
    meta = job["metadata"]
    meta.update(uid="job-" + meta["name"])
    job["status"] = dict(succeeded=1, conditions=[dict(type="Complete", status="True")])
    pod = deepcopy(job["spec"]["template"])
    owner = dict(apiVersion="batch/v1", kind="Job", name=meta["name"], uid=meta["uid"], controller=True)
    pod["metadata"].update(uid="pod-" + meta["name"], namespace=NAMESPACE, ownerReferences=[owner])
    pod["metadata"]["labels"]["batch.kubernetes.io/controller-uid"] = meta["uid"]
    container = pod["spec"]["containers"][0]
    container.update(terminationMessagePath="/dev/termination-log", terminationMessagePolicy="File")
    pod["spec"].update(nodeName="synthetic", serviceAccountName="default", dnsPolicy="ClusterFirst")
    observed = "containerd://" + config if config else container["image"]
    status = dict(name=container["name"], restartCount=0, imageID=observed, state=dict(terminated=dict(exitCode=0)))
    pod.update(apiVersion="v1", kind="Pod", status=dict(phase="Succeeded", containerStatuses=[status]))
    return job, dict(apiVersion="v1", kind="PodList" if config else "List", items=[pod])


def test_saved_staged_jobs_can_be_replayed_offline_without_issuing_proofs(reviewed, tmp_path, capsys):
    review, args = reviewed
    draft = cli(capsys, **args)
    stages = {role: str(i) * 64 for i, role in enumerate(ROLES, 1)}
    jobs = checks._jobs(PULL, NAMESPACE, review["plan"], args["plan"][1], args["review"][1], stages=stages)

    def pin(role, template):
        job, pods = observe(template, None)
        return role, *save(tmp_path / (role + "-job"), job), *save(tmp_path / (role + "-pods"), pods)

    rows = [pin(role, jobs[role]) for role in ROLES]
    replay = cli(capsys, **args, replay=rows)
    assert replay == dict(draft, jobs=jobs, replayed=list(ROLES))
    assert not replay["qualified"] and not replay["submitted"]
    for value in ("not-a-pin", "e" * 64):
        changed = deepcopy(jobs["control"])
        changed["metadata"]["annotations"][checks.image_promotion.QUALIFICATION_STAGE] = value
        cli(capsys, **args, replay=[pin("control", changed), *rows[1:]], reject=True)
    cli(capsys, **args, replay=[pin("control", draft["jobs"]["control"]), *rows[1:]], reject=True)


def test_replay_checks_fixed_commands_even_when_job_and_pod_agree(reviewed, tmp_path, capsys):
    report, args = reviewed
    result = cli(capsys, **args)
    configs = {r["role"]: r["config"] for r in report["oci"]["images"].values()}

    def pin(role, job, pods):
        return role, *save(tmp_path / (role + "-job"), job), *save(tmp_path / (role + "-pods"), pods)

    rows = [pin(r, *observe(result["jobs"][r], configs[r] if i else None)) for i, r in enumerate(ROLES)]
    checked = cli(capsys, **args, replay=rows[::-1])
    assert checked == dict(result, replayed=list(ROLES))
    assert not {"proof", "jobUID", "podUID", "podImages"}.intersection(checked)
    for flag in ("qualified", "approved", "submitted", "deployed", "network_isolation_verified"):
        assert checked[flag] is False
    for bad in (rows[:-1], [rows[0], *rows[:2]], [(*rows[0][:-1], "a" * 64), *rows[1:]]):
        cli(capsys, **args, replay=bad, reject=True)
    for fault in ("skip", "empty", "foreign", "role", "extra", "token", "deadline", "uid", "digest", "same-pod",
                  "exit", "another", "truncated", "changed", "mount", "env", "sidecar", "writable", "restarted"):
        job, listing = observe(result["jobs"]["control"], configs["control"])
        pod = listing["items"][0]
        status = pod["status"]["containerStatuses"][0]
        for entry in (job["spec"]["template"], pod):
            spec = entry["spec"]
            container = spec["containers"][0]
            if fault == "skip":
                container.update(command=["/bin/true"], args=[])
            elif fault == "empty":
                container.update(command=[], args=[])
            elif fault == "foreign":
                container["image"] = container["image"].replace(PULL, "other.invalid")
            elif fault == "role":
                container["image"] = container["image"].replace("/control@", "/web@")
            elif fault == "token":
                spec["automountServiceAccountToken"] = True
            elif fault == "changed":
                entry["metadata"]["annotations"][TOKEN] = report["plan_fingerprint"]
            elif fault == "mount":
                spec["volumes"][0] = dict(name="scratch", hostPath=dict(path="/tmp"))
            elif fault == "env":
                container["envFrom"] = [{"secretRef": {"name": "unrequested"}}]
            elif fault == "sidecar":
                spec["initContainers"] = [deepcopy(container)]
            elif fault == "writable":
                container["securityContext"]["readOnlyRootFilesystem"] = False
        if fault == "extra":
            listing["items"].append(deepcopy(pod))
        elif fault == "truncated":
            listing["metadata"] = {"continue": "next"}
        elif fault == "deadline":
            job["spec"].pop("activeDeadlineSeconds")
        elif fault == "uid":
            pod["metadata"]["ownerReferences"][0]["uid"] = "previous"
        elif fault == "same-pod":
            pod["metadata"]["uid"] = "pod-" + result["jobs"]["web"]["metadata"]["name"]
        elif fault == "digest":
            status["imageID"] = "containerd://" + configs["web"]
        elif fault == "exit":
            status["state"]["terminated"]["exitCode"] = 137
        elif fault == "another":
            job["metadata"]["namespace"] = "different"
        elif fault == "restarted":
            status["restartCount"] = 1
        cli(capsys, **args, replay=[pin("control", job, listing), *rows[1:]], reject=True)
