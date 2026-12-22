"""Initial promotion with real sealed pilot receipts, a simulated seed and no live consumers."""

from argparse import ArgumentParser
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import subprocess

import pytest

from scripts.dev import image_promotion as flow, release_inventory as ledger, review_cpu_pilot
from . import test_cpu_pilot_review as initial, test_plan_cpu_checks as checks, test_site_promotion


batch, stage, pilot = initial.batch, initial.stage, initial.pilot


class Seed:
    def __init__(self, base, pilot):
        self.commands = ArgumentParser()
        flow.configure(self.commands.add_subparsers(dest="command", required=True))
        self.site = dict(namespace="test-system", release="test", helm=["helm"], timeout="1m",
                         kubectl=["kubectl"], qualificationNamespace=checks.NAMESPACE,
                         stateDirectory=str(base), candidateDirectory=str(base / "candidates"),
                         candidate=dict(url="https://stage.invalid", pull="stage.invalid"),
                         formal=dict(url="https://formal.invalid", pull="formal.invalid"))
        self.path = base / "site.json"
        ledger.write(self.path, self.site)
        self.pending = base / "pending.json"
        self.prepared = base / "prepared-image-values.json"
        self.state = base / "releases.json"
        self.plan, self.values = base / "plan.json", base / "values.json"
        self.candidate = test_site_promotion.Registry(self.site["candidate"]["url"])
        self.formal = test_site_promotion.Registry(self.site["formal"]["url"])
        self.phase, self.version = "deployed", 1
        self.upgrades = self.sweeps = self.checks = 0
        self.fail = None
        report = review_cpu_pilot.review(**pilot)
        self.reviewed, self.store = report["plan"], pilot["store"]
        self.review = checks.save(base / "cpu-review.json", report)
        self.cpu_plan = checks.save(base / "cpu-plan.json", self.reviewed)
        self.jobs, self.receipts = {}, {}
        repo = pilot["root"]
        if initial.build.git(repo, "branch", "--show-current") != "main":
            initial.build.git(repo, "branch", "main")
        self.catalog = ledger.read(repo / initial.completed.single.updates.CATALOG)
        pins = {}
        for role, _, _, source, _ in pilot["receipts"]:
            rec = ledger.read(Path(source))
            name, digest, _ = flow.check_receipt(rec, self.catalog)
            assert name == role
            self.receipts[role] = Path(source)
            pins[role] = flow.pin("formal.invalid", role, digest)
        worker = pins.pop("worker-data")
        source = Path(__file__).resolve().parents[2] / "config/kubernetes/workstation-cpu.example.json"
        config = json.loads(source.read_bytes())["clusterConfiguration"]
        config["profiles"][0]["image"] = worker
        self.desired = dict(images=pins, clusterConfiguration=config)
        refs = {role: f"stage.invalid/sim-platform-build/{role}@{digest}"
                for role, digest in self.reviewed["images"].items()}
        self.candidate_values = dict(images=refs, clusterConfiguration=deepcopy(config))
        self.candidate_values["clusterConfiguration"]["profiles"][0]["image"] = refs.pop("worker-data")
        self.candidate_values["releaseImageBindings"] = flow.image_bindings(self.candidate_values)
        self.defaults = dict(unchangedDefault=True, serverDefault=1)
        self.manifest = b"kind: ConfigMap\nmetadata: {name: initial}\n"
        self.explicit = None
        ledger.write(self.values, self.desired)
        self.live = None

    def run(self, name, *args):
        parsed = self.commands.parse_args([name, "--site", str(self.path), *map(str, args)])
        return flow.run(parsed, self.catalog)

    def stage(self):
        for source in self.receipts.values():
            self.run("stage", source, "--for-plan", self.cpu_plan[0], "--oci-store", self.store)

    def qualify(self, *options):
        self.run("qualify-cpu-pilot", "--review", *self.review, "--plan", *self.cpu_plan, *options)

    def templates(self):
        with redirect_stdout(StringIO()) as output:
            self.qualify("--print-jobs")
        return json.loads(output.getvalue())

    def observe(self):
        for role, job in self.templates()["jobs"].items():
            config = ledger.read(self.receipts[role])["local_id"] if role != "web" else None
            self.jobs[role] = checks.observe(job, config)

    def proof(self, role):
        return flow.proof_path(self.path.parent, role, self.reviewed["images"][role])

    def call(self, name="promote", revision="r2", *, pinned=True):
        ledger.write(self.plan, dict(self.reviewed, revision=revision))
        if name in {"withdraw", "confirm"}:
            return self.run(name, revision)
        args = ["--cpu-review", *self.review, "--cpu-plan", *self.cpu_plan] if pinned else []
        self.run(name, self.plan, "--from", "none", "--values", self.values, *args)

    def helm(self, cmd):
        if cmd[0] == "kubectl":
            assert cmd[:3] == ["kubectl", "-n", checks.NAMESPACE]
            for job, listing in self.jobs.values():
                if cmd[3:] == ["get", "job", job["metadata"]["name"], "-o", "json"]:
                    return deepcopy(job)
                selector = "batch.kubernetes.io/controller-uid=" + job["metadata"]["uid"]
                if cmd[3:] == ["get", "pods", "-l", selector, "-o", "json"]:
                    return deepcopy(listing)
            if cmd[3:5] == ["get", "job"]:
                raise subprocess.CalledProcessError(1, cmd)
            raise AssertionError(cmd)
        assert cmd[:3] == ["helm", "-n", "test-system"]
        if self.version is None:
            raise subprocess.CalledProcessError(1, cmd)
        if cmd[3:5] == ["get", "values"]:
            assert cmd[5] == "test" and cmd[cmd.index("--revision") + 1] in {"1", "3"}
            values = self.defaults if "--all" in cmd else {}
            return deepcopy({**values, **self.candidate_values})
        assert cmd[3:] == ["status", "test", "-o", "json"]
        if self.fail == "drift" and self.formal.copies:
            self.version = 2
        return dict(name="test", namespace="test-system", version=self.version, info=dict(status=self.phase))

    def upgrade(self, cmd):
        assert cmd[3:5] == ["upgrade", "test"] and "--atomic" in cmd and self.pending.is_file()
        self.upgrades += 1
        if self.fail == "before":
            raise subprocess.CalledProcessError(1, cmd)
        if self.fail == "atomic":
            self.version += 2
            raise subprocess.CalledProcessError(1, cmd)
        self.version += 1
        self.live = ledger.read(Path(cmd[cmd.index("--values") + 1]))
        if self.fail == "after":
            raise subprocess.CalledProcessError(1, cmd)

    def readback(self, site, state, formal, legacy, **options):
        if self.live is None:
            raise ValueError("Seed still uses the candidate registry")
        revision = state["current"]["revision"]
        assert revision == "r" + str(self.version)
        assert not flow.check_values(site, state, self.live, legacy)
        assert self.live["releaseImageBindings"] == flow.image_bindings(self.live)
        if "cpu_settings" in options:
            given, effective, claim = options["cpu_settings"]
            flow.cpu.release_site.settings_digest(self.explicit or self.live, given)
            flow.cpu.release_site.settings_digest(self.live["clusterConfiguration"], effective)
            flow.cpu.release_site.check_controller_claim(claim, self.explicit or self.live, self.live)
        return dict(legacyBindings={}, imageBindingsDigest=flow.bindings_digest(revision, flow.image_overlay(self.live)))


@pytest.fixture
def trial(pilot, tmp_path, monkeypatch):
    seed = Seed(tmp_path, pilot)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    operate, run = flow.operate, subprocess.run

    def invoke(args, *other, **kwargs):
        if args.command == "sweep":
            assert seed.state.exists() and not seed.pending.exists()
            seed.sweeps += 1
            return
        return operate(args, *other, **kwargs)

    def execute(cmd, **options):
        if cmd[0] == "git":
            return run(cmd, **options)
        if cmd[:5] == ["helm", "-n", "test-system", "get", "manifest"]:
            assert cmd[5:] == ["test", "--revision", "1"]
            return subprocess.CompletedProcess(cmd, 0, seed.manifest)
        assert cmd[0] == "helm" and options == {"check": True}
        seed.upgrade(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    def verify(*args):
        seed.checks += 1

    monkeypatch.setattr(flow, "operate", invoke)
    monkeypatch.setattr(flow, "client", lambda cfg: seed.formal if cfg == seed.site["formal"] else seed.candidate)
    monkeypatch.setattr(flow, "command_json", seed.helm)
    monkeypatch.setattr(flow, "live_readback", seed.readback)
    monkeypatch.setattr(flow, "verify_models", verify)
    monkeypatch.setattr(subprocess, "run", execute)
    seed.stage()
    seed.observe()
    return seed


@pytest.fixture
def seed(trial):
    trial.qualify()
    return trial


def test_print_jobs_uses_only_the_three_local_staging_records_at_an_empty_site(trial, monkeypatch):
    def forbidden(*args):
        pytest.fail("Job output must not query services or write evidence")

    monkeypatch.setattr(flow, "client", forbidden)
    monkeypatch.setattr(flow, "command_json", forbidden)
    monkeypatch.setattr(ledger, "write", forbidden)
    output = trial.templates()
    assert trial.templates() == output and sorted(output["jobs"]) == list(review_cpu_pilot.ROLES)
    assert not any(output[k] for k in ("approved", "qualified", "submitted", "deployed", "replayed"))
    for role, job in output["jobs"].items():
        path = flow._candidate_path(trial.site, ledger.read(trial.receipts[role]))
        pin = sha256(path.read_bytes()).hexdigest()
        for item in (job, job["spec"]["template"]):
            assert item["metadata"]["annotations"]["sim-platform.io/qualification-stage-sha256"] == pin
        assert not trial.proof(role).exists()
    for marker in (trial.state, trial.pending):
        marker.write_text("{}")
        with pytest.raises(ValueError, match="empty site"):
            trial.templates()
        marker.unlink()
    path.unlink()
    with pytest.raises(FileNotFoundError):
        trial.templates()


def test_same_cpu_plan_restage_invalidates_the_old_job_and_mixed_group(seed):
    old = seed.templates()
    saved = {role: seed.proof(role).read_bytes() for role in review_cpu_pilot.ROLES}
    seed.stage()
    assert seed.templates() == old
    path = flow._candidate_path(seed.site, ledger.read(seed.receipts["web"]))
    ledger.write(path, dict(ledger.read(path), retireLocal=True))
    with pytest.raises(ValueError, match="Stage the reviewed"):
        seed.templates()
    seed.stage()
    current = seed.templates()
    changed = [role for role, job in current["jobs"].items()
               if job["metadata"]["name"] != old["jobs"][role]["metadata"]["name"]]
    assert changed == ["web"]
    with pytest.raises(subprocess.CalledProcessError) as missing:
        seed.qualify()
    assert current["jobs"]["web"]["metadata"]["name"] in missing.value.cmd
    assert all(seed.proof(role).read_bytes() == raw for role, raw in saved.items())
    with pytest.raises(ValueError, match="live CPU qualification"):
        seed.call("reserve")
    seed.observe()
    seed.qualify()
    proof = ledger.read(seed.proof("web"))
    assert proof["jobUID"] != json.loads(saved["web"])["jobUID"]
    assert proof["qualificationStageSha256"] == proof["stagedRecordSha256"] == sha256(path.read_bytes()).hexdigest()
    seed.proof("control").write_bytes(saved["control"])
    with pytest.raises(ValueError, match="Mixed or incomplete"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.formal.copies
    seed.qualify()
    seed.call("reserve")
    assert seed.pending.exists()


def test_live_pilot_requires_all_three_exact_jobs_and_a_single_stage(trial):
    for role in review_cpu_pilot.ROLES:
        with pytest.raises(ValueError, match="qualify-cpu-pilot"):
            trial.run("qualify", trial.receipts[role], "--job", trial.jobs[role][0]["metadata"]["name"])
    stripped = ledger.read(trial.receipts["web"])
    del stripped["local_oci"]
    source = trial.path.with_name("unsealed.json")
    ledger.write(source, stripped)
    with pytest.raises(ValueError, match="qualify-cpu-pilot"):
        trial.run("qualify", source, "--job", "web")
    jobs = deepcopy(trial.jobs)
    for fault in ("wrong-command", "foreign-name", "missing", "shared-uid", "review", "swapped",
                  "job-stage", "template-stage", "pod-stage"):
        trial.jobs = deepcopy(jobs)
        job, listing = trial.jobs["worker-data"]
        pod = listing["items"][0]
        if fault == "wrong-command":
            for target in (job["spec"]["template"], pod):
                target["spec"]["containers"][0].update(command=["/bin/true"], args=[])
        elif fault == "foreign-name":
            status = pod["status"]["containerStatuses"][0]
            status["imageID"] = pod["spec"]["containers"][0]["image"].replace("stage.invalid", "other.invalid")
        elif fault == "missing":
            listing["items"].clear()
        elif fault == "shared-uid":
            pod["metadata"]["uid"] = trial.jobs["control"][0]["metadata"]["uid"]
        elif fault == "review":
            for target in (job, job["spec"]["template"], pod):
                target["metadata"]["annotations"][checks.checks.REVIEW] = "a" * 64
        elif fault.endswith("-stage"):
            target = {"job-stage": job, "template-stage": job["spec"]["template"], "pod-stage": pod}[fault]
            target["metadata"]["annotations"].pop(flow.QUALIFICATION_STAGE)
        else:
            listing["items"] = trial.jobs["control"][1]["items"]
        with pytest.raises(ValueError):
            trial.qualify()
        assert all(not trial.proof(role).exists() for role in review_cpu_pilot.ROLES)
    assert not trial.pending.exists() and not trial.formal.copies


def test_live_pilot_rechecks_registry_and_inputs_before_issuing_proofs(trial, monkeypatch):
    third = "worker-data"
    receipt = ledger.read(trial.receipts[third])
    key = ("sim-platform-build/" + third, flow.candidate_tag(receipt))
    original = trial.candidate.index[key]
    trial.candidate.index[key] = (original[0], original[1], b"{}")
    with pytest.raises(ValueError, match="candidate registry"):
        trial.qualify()
    trial.candidate.index[key] = original
    record = flow._candidate_path(trial.site, receipt)
    stage = ledger.read(record)
    ledger.write(record, dict(stage, retireLocal=True))
    with pytest.raises(ValueError, match="Stage the reviewed"):
        trial.qualify()
    ledger.write(record, stage)

    def drift(cmd):
        if "pods" in cmd:
            ledger.write(record, dict(stage, staged=0))
        return trial.helm(cmd)

    monkeypatch.setattr(flow, "command_json", drift)
    with pytest.raises(ValueError, match="changed"):
        trial.qualify()
    assert all(not trial.proof(role).exists() for role in review_cpu_pilot.ROLES)


def test_live_pilot_pins_raw_sealed_and_plan_bytes(trial):
    receipt = trial.receipts["control"]
    raw = receipt.read_bytes()
    receipt.write_bytes(raw + b" ")
    trial.stage()
    with pytest.raises(ValueError, match="Stage the reviewed"):
        trial.qualify()
    receipt.write_bytes(raw)
    plan = Path(trial.cpu_plan[0])
    raw = plan.read_bytes()
    plan.write_bytes(raw + b" ")
    trial.stage()
    plan.write_bytes(raw)
    with pytest.raises(ValueError, match="Stage the reviewed"):
        trial.qualify()
    trial.stage()
    trial.qualify()
    proofs = {role: ledger.read(trial.proof(role)) for role in review_cpu_pilot.ROLES}
    assert len({p[flow.cpu.GROUP] for p in proofs.values()}) == 1
    assert len({p[k] for p in proofs.values() for k in ("jobUID", "podUID")}) == 6
    for role, proof in proofs.items():
        assert proof["qualificationPlanSha256"] == trial.cpu_plan[1]
        assert proof["cpuReviewSha256"] == trial.review[1]
        assert proof["cpuReceipts"] == ledger.read(Path(trial.review[0]))["evidence"]["receipts"][role]


def test_first_prepare_refuses_generic_or_mixed_pilot_evidence(seed):
    with pytest.raises(ValueError, match="complete pinned pilot"):
        seed.call("reserve", pinned=False)
    path = seed.proof("web")
    proof = ledger.read(path)
    for field in (flow.cpu.GROUP, "cpuReviewSha256", "stagedRecordSha256", "qualificationStageSha256",
                  "cpuJobSha256", "jobUID"):
        ledger.write(path, {**proof, field: "b" * 64})
        with pytest.raises(ValueError, match="CPU"):
            seed.call("reserve")
    ledger.write(path, proof)
    ledger.write(seed.path, dict(seed.site, qualificationNamespace="another"))
    with pytest.raises(ValueError, match="Stage the reviewed"):
        seed.call("prepare")
    assert not seed.pending.exists() and not seed.prepared.exists() and not seed.formal.copies


def test_interrupted_qualification_cannot_mix_with_a_previous_run(seed, monkeypatch):
    job, pods = seed.jobs["control"]
    job["metadata"]["uid"] = pods["items"][0]["metadata"]["ownerReferences"][0]["uid"] = "new-job"
    original = ledger.write

    def interrupt(path, data):
        if path == seed.proof("web"):
            raise OSError("interrupted write")
        original(path, data)

    with monkeypatch.context() as context:
        context.setattr(ledger, "write", interrupt)
        with pytest.raises(OSError, match="interrupted write"):
            seed.qualify()
    with pytest.raises(ValueError, match="Mixed or incomplete"):
        seed.call()
    assert not seed.pending.exists() and not seed.formal.copies
    seed.qualify()
    seed.call("reserve")
    with pytest.raises(ValueError, match="empty site"):
        seed.qualify()


def test_first_release_requires_a_deployed_seed_before_preparation(seed):
    for command, version, phase, revision in (
        ("promote", 1, "deployed", "r1"), ("promote", None, None, "r2"),
        ("promote", 1, "pending-upgrade", "r2"), ("promote", 2, "deployed", "r2"),
        ("prepare", 1, "failed", "r2"), ("reserve", 1, "deployed", "r3"),
        ("prepare", True, "deployed", "r2"), ("reserve", 0, "deployed", "r1"),
    ):
        seed.version, seed.phase = version, phase
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            seed.call(command, revision)
        assert not seed.pending.exists() and not seed.prepared.exists() and not seed.state.exists()
        assert not seed.formal.copies and not seed.checks and not seed.upgrades and not seed.sweeps


def test_seed_site_identity_is_required_before_copying_any_images(seed, monkeypatch):
    for key in ("name", "namespace"):
        sample = dict(name="test", namespace="test-system", version=1, info=dict(status="deployed"))
        del sample[key]
        for observed in (sample, {**sample, key: "elsewhere"}):
            monkeypatch.setattr(flow, "command_json", lambda cmd, current=observed: current)
            with pytest.raises(ValueError, match="deployed Helm seed"):
                seed.call()
            assert not seed.pending.exists() and not seed.formal.copies and not seed.upgrades


def test_initial_release_cannot_snapshot_a_consumer_from_revision_none(seed):
    workload = dict(cluster=0, namespace="infra", name="worker", kind="Deployment", group="containers",
                    container="app", role="control")
    ledger.write(seed.path, dict(seed.site, consumers=[["kubectl"]], releaseWorkloads=[workload]))
    seed.stage()
    seed.observe()
    seed.qualify()
    external = {"0/infra/Deployment/worker/containers/app": seed.desired["images"]["control"]}
    ledger.write(seed.values, dict(seed.desired, releaseWorkloadImages=external))
    with pytest.raises(ValueError, match="auxiliary"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.prepared.exists() and not seed.state.exists()
    assert not seed.formal.copies and not seed.checks and not seed.upgrades and not seed.sweeps


def test_failed_before_upgrade_can_retry_the_same_plan_from_an_unchanged_seed(seed):
    seed.call("reserve")
    token = ledger.read(seed.pending)[flow.cpu.GROUP]
    seed.fail = "before"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    assert seed.pending.is_file() and seed.prepared.is_file() and not seed.state.exists()
    seed.fail = None
    seed.call()
    accepted = ledger.read(seed.state)
    assert set(accepted) == {"current", "rollback"}
    assert ledger.read(seed.path.with_name("observed-r2.json"))[flow.cpu.GROUP] == token
    assert accepted["current"]["revision"] == "r2" and accepted["rollback"] is None
    assert flow.records(accepted) == seed.reviewed["images"] and not seed.pending.exists()
    assert seed.upgrades == 2 and seed.sweeps == 1


@pytest.mark.parametrize("phase", ["reserve", "prepare", "promote"])
def test_first_worker_must_use_the_reviewed_data_image_not_just_reference_it(seed, phase):
    # S3 staging is a separate consumer. A complete set of image digests does not
    # prove that the process serving the dataset routes is running the worker.
    config = seed.desired["clusterConfiguration"]
    profile, = config["profiles"]
    config["input_staging_images"] = {profile["id"]: profile["image"]}
    profile["image"] = seed.desired["images"]["web"]
    ledger.write(seed.values, seed.desired)
    with pytest.raises(ValueError, match="worker-data"):
        seed.call(phase)
    assert not seed.pending.exists() and not seed.prepared.exists() and not seed.state.exists()
    assert not seed.formal.copies and not seed.checks and not seed.upgrades and not seed.sweeps


def test_first_worker_allows_explicit_matching_s3_transfer_image(seed):
    config = seed.desired["clusterConfiguration"]
    profile, = config["profiles"]
    config["input_staging_images"] = {profile["id"]: profile["image"]}
    ledger.write(seed.values, seed.desired)
    seed.call("reserve")
    assert seed.pending.exists() and len(seed.formal.copies) == 3 and not seed.upgrades


def test_first_release_requires_the_cpu_import_handler(seed):
    config = seed.desired["clusterConfiguration"]
    config["profiles"][0]["handlers"].remove("cli.dataset_transfer")
    ledger.write(seed.values, seed.desired)
    with pytest.raises(ValueError, match="handler"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.formal.copies and not seed.upgrades


@pytest.mark.parametrize("first", ["reserve", "prepare"])
def test_initial_retry_cannot_silently_change_execution_settings(seed, first):
    seed.call(first)
    original = seed.pending.read_bytes()
    copies = deepcopy(seed.formal.copies)
    alternate = deepcopy(seed.desired)
    alternate["clusterConfiguration"]["dispatch_workers"] += 1
    ledger.write(seed.values, alternate)
    with pytest.raises(ValueError, match="CPU"):
        seed.call("prepare")
    assert seed.pending.read_bytes() == original and not seed.state.exists()
    assert seed.formal.copies == copies and not seed.upgrades
    ledger.write(seed.values, seed.desired)
    seed.call()
    assert not seed.pending.exists() and seed.upgrades == 1


@pytest.mark.parametrize("change", ["settings", "effective-config", "input-only"])
def test_initial_confirmation_binds_the_formal_cpu_values(seed, change):
    seed.fail = "after"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    journal = seed.pending.read_bytes()
    correct = deepcopy(seed.live)
    if change == "settings":
        seed.live["clusterConfiguration"]["dispatch_workers"] += 1
    elif change == "effective-config":
        seed.live["clusterConfiguration"]["profiles"][0]["handlers"].remove("cli.dataset_transfer")
        seed.explicit = correct
    else:
        seed.live["namespaceQuota"] = {"pods": "10"}
    with pytest.raises(ValueError, match="settings|configuration"):
        seed.call("confirm")
    assert seed.pending.read_bytes() == journal and not seed.state.exists()
    assert not (seed.state.parent / "observed-r2.json").exists()
    assert seed.upgrades == 1 and not seed.sweeps
    seed.explicit = correct
    seed.live = dict(correct, defaultedByChart=True)
    seed.call("confirm")
    assert not seed.pending.exists() and ledger.read(seed.state)["current"]["revision"] == "r2"


def test_seed_journal_never_guesses_settings_for_an_interrupted_upgrade(seed):
    seed.fail = "after"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    original = ledger.read(seed.pending)
    for missing in ((flow.cpu.VALUES,), (flow.cpu.CONFIG,), (flow.cpu.VALUES, flow.cpu.CONFIG)):
        old = {k: v for k, v in original.items() if k not in missing}
        ledger.write(seed.pending, old)
        with pytest.raises(ValueError, match="Incomplete CPU"):
            seed.call("confirm")
        assert ledger.read(seed.pending) == old and not seed.state.exists()
    ledger.write(seed.pending, original)
    seed.call("confirm")
    observed = seed.state.parent / "observed-r2.json"
    current = ledger.read(observed)
    assert current[flow.cpu.VALUES] == original[flow.cpu.VALUES]
    assert current[flow.cpu.CONFIG] == original[flow.cpu.CONFIG]
    assert current[flow.cpu.SEED] == original[flow.cpu.SEED]
    ledger.write(seed.values, dict(seed.desired, changed=True))
    with pytest.raises(ValueError, match="CPU pilot settings"):
        seed.call()
    ledger.write(seed.values, seed.desired)
    # Compatibility applies only to historical observations, never to pending work.
    ledger.write(observed, {k: v for k, v in current.items() if k not in (*missing, flow.cpu.SEED)})
    seed.call()
    assert seed.upgrades == 1 and not seed.pending.exists()


@pytest.mark.parametrize("drift", ["explicit", "effective", "controller-claim", "none"])
def test_formal_readback_compares_overrides_and_effective_config_separately(monkeypatch, drift):
    site = dict(helm=["helm"], kubectl=["kubectl"], release="station", namespace="short")
    config = {"dispatch_workers": 1}
    values = dict(clusterConfiguration=config, controllerDataClaim="pilot-data")
    pins = (flow.cpu.release.fingerprint(values), flow.cpu.release.fingerprint(config), "pilot-data")
    commands = []

    def observe(command):
        commands.append(command[3:])
        assert command[:3] == ["helm", "-n", "short"]
        if command[3] == "status":
            return dict(version=12, info=dict(status="deployed"))
        if "--all" in command:
            effective = dict(dispatch_workers=2) if drift == "effective" else config
            claim = "" if drift == "controller-claim" else "pilot-data"
            return dict(clusterConfiguration=effective, defaultedByChart=True, controllerDataClaim=claim)
        assert command[3:] == ["get", "values", "station", "--revision", "12", "-o", "json"]
        return dict(values, unexpected=True) if drift == "explicit" else values

    class Matched(Exception):
        pass

    def stop(*args):
        assert drift == "none"
        raise Matched

    api = flow.cpu.release_site
    monkeypatch.setattr(api, "command_json", observe)
    monkeypatch.setattr(api, "check_values", stop)
    with pytest.raises(Matched if drift == "none" else ValueError):
        api.live_readback(site, {"current": {"revision": "r12"}}, None, require_bindings=True, cpu_settings=pins)
    assert len(commands) == 3


def test_interrupted_after_upgrade_requires_explicit_confirmation(seed):
    seed.fail = "after"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    assert seed.version == 2
    journal, copies = seed.pending.read_bytes(), deepcopy(seed.formal.copies)
    with pytest.raises(ValueError):
        seed.call()
    assert seed.pending.read_bytes() == journal and not seed.state.exists()
    assert seed.formal.copies == copies and seed.upgrades == 1 and not seed.sweeps
    ledger.write(seed.path, dict(seed.site, namespace="other-system"))
    with pytest.raises(ValueError, match="different site"):
        seed.call("confirm")
    ledger.write(seed.path, seed.site)
    assert seed.pending.read_bytes() == journal and not seed.state.exists()
    seed.call("confirm")
    assert not seed.pending.exists() and ledger.read(seed.state)["current"]["revision"] == "r2"


def test_repeating_confirmed_release_requires_original_cpu_pins(seed):
    seed.call()
    # Confirmation uses the accepted history even after candidate cleanup.
    for role, source in seed.receipts.items():
        flow._candidate_path(seed.site, ledger.read(source)).unlink()
        seed.proof(role).unlink()
    seed.call()
    assert seed.upgrades == 1 and seed.sweeps == 2
    changed = ledger.read(Path(seed.review[0]))
    changed["evidence"]["limits_sha256"] = "a" * 64
    seed.review = checks.save(seed.path.with_name("replaced-review.json"), changed)
    with pytest.raises(ValueError, match="different CPU pilot"):
        seed.call()
    assert seed.upgrades == 1 and seed.sweeps == 2


def test_first_publication_does_not_accept_a_truncated_plan_or_a_new_stage(seed):
    original = deepcopy(seed.reviewed)
    del seed.reviewed["rebuild"]
    with pytest.raises(ValueError, match="formal CPU release plan"):
        seed.call("prepare")
    seed.reviewed = original
    marker = flow._candidate_path(seed.site, ledger.read(seed.receipts["web"]))
    ledger.write(marker, dict(ledger.read(marker), staged=0))
    with pytest.raises(ValueError, match="live CPU qualification"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.formal.copies


@pytest.mark.parametrize("point", ["models", "after-copy"])
def test_pilot_rechecks_the_locked_inputs_before_copying_and_upgrading(seed, point, monkeypatch):
    def drift():
        path = seed.proof("worker-data")
        ledger.write(path, dict(ledger.read(path), jobUID="another"))

    def status(cmd):
        if seed.formal.copies:
            drift()
        return seed.helm(cmd)

    if point == "models":
        monkeypatch.setattr(flow, "verify_models", lambda *args: drift())
    else:
        monkeypatch.setattr(flow, "command_json", status)
    with pytest.raises(ValueError, match="changed"):
        seed.call()
    assert not seed.upgrades and not seed.state.exists()
    assert bool(seed.formal.copies) == seed.pending.exists() == (point == "after-copy")


@pytest.mark.parametrize("change", ["supplied", "effective", "manifest"])
def test_prepared_seed_cannot_change_at_the_same_helm_revision(seed, change):
    seed.call("reserve")
    journal, copies = seed.pending.read_bytes(), deepcopy(seed.formal.copies)
    if change == "supplied":
        seed.candidate_values["unchangedDefault"] = True
    elif change == "effective":
        seed.defaults["serverDefault"] = 2
    else:
        seed.manifest += b"# changed\n"
    with pytest.raises(ValueError, match="seed|settings"):
        seed.call()
    assert seed.pending.read_bytes() == journal and seed.formal.copies == copies
    assert not seed.prepared.exists() and not seed.upgrades and not seed.state.exists()


def test_recheck_seed_after_publishing_images_before_first_upgrade(seed, monkeypatch):
    def read(cmd):
        if seed.formal.copies:
            seed.manifest = b"other seed manifest\n"
        return seed.helm(cmd)

    monkeypatch.setattr(flow, "command_json", read)
    with pytest.raises(ValueError, match="seed"):
        seed.call()
    assert seed.formal.copies and seed.prepared.exists() and seed.pending.exists()
    assert not seed.upgrades and not seed.state.exists() and not seed.sweeps


def test_lookup_of_pinned_seed_from_history_does_not_prove_it_is_current(seed, monkeypatch):
    # Simulate Helm switching while the last pinned snapshot is still being read.
    original = flow.release_helm.recovery_inputs

    def late_switch(*args):
        result = original(*args)
        if seed.formal.copies:
            seed.version = 2
        return result

    monkeypatch.setattr(flow.release_helm, "recovery_inputs", late_switch)
    with pytest.raises(ValueError, match="confirm"):
        seed.call()
    assert seed.pending.exists() and not seed.upgrades and not seed.state.exists() and not seed.sweeps


def test_no_seed_pin_is_inferred_for_an_old_reservation(seed):
    seed.call("reserve")
    legacy = ledger.read(seed.pending)
    legacy.pop(flow.cpu.SEED)
    ledger.write(seed.pending, legacy)
    copies = deepcopy(seed.formal.copies)
    with pytest.raises(ValueError, match="settings|seed"):
        seed.call("prepare")
    assert ledger.read(seed.pending) == legacy and not seed.prepared.exists() and seed.formal.copies == copies


def _persistent_seed(seed, *, inherited=False):
    from .test_seed_recovery import _render

    seed.defaults.update(clusterConfigMap="cpu-config", replicas=dict(api=1, orchestrator=1, web=1))
    source = seed.defaults if inherited else seed.candidate_values
    source["controllerDataClaim"] = "pilot-data"
    seed.manifest = _render(seed.defaults | seed.candidate_values).replace(b"station-", b"test-")


@pytest.mark.parametrize("command,formal", [("reserve", None), ("prepare", ""), ("promote", "another-claim")])
def test_formal_controller_claim_must_match_the_effective_seed_before_copy(seed, command, formal):
    # A seed can inherit a claim from the Chart. Its overrides alone are not authoritative.
    _persistent_seed(seed, inherited=True)
    if formal is not None:
        ledger.write(seed.values, dict(seed.desired, controllerDataClaim=formal))
    with pytest.raises(ValueError, match="controller|PVC"):
        seed.call(command)
    assert not seed.pending.exists() and not seed.prepared.exists() and not seed.state.exists()
    assert not seed.formal.copies and not seed.upgrades and not seed.checks


def test_seed_controller_claim_must_actually_be_mounted_before_preparation(seed):
    _persistent_seed(seed)
    ledger.write(seed.values, dict(seed.desired, controllerDataClaim="pilot-data"))
    seed.manifest = seed.manifest.replace(b"pilot-data", b"different-data")
    with pytest.raises(ValueError, match="seed|controller|PVC"):
        seed.call("prepare")
    assert not seed.pending.exists() and not seed.prepared.exists() and not seed.formal.copies


def test_temporary_seed_accepts_omitted_claim_but_not_an_unverified_volume(seed):
    seed.defaults["controllerDataClaim"] = ""
    ledger.write(seed.values, dict(seed.desired, controllerDataClaim="new-data"))
    with pytest.raises(ValueError, match="controller"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.formal.copies
    ledger.write(seed.values, seed.desired)
    seed.call()
    assert seed.upgrades == 1 and not seed.pending.exists()


def test_matching_controller_claim_reuses_the_verified_seed_until_confirmation(seed, monkeypatch):
    _persistent_seed(seed)
    ledger.write(seed.values, dict(seed.desired, controllerDataClaim="pilot-data"))
    snapshots = []
    snapshot = flow.cpu.snapshot

    def record(site, version):
        snapshots.append(version)
        return snapshot(site, version)

    monkeypatch.setattr(flow.cpu, "snapshot", record)
    seed.call()
    assert snapshots == [1, 1]  # Prepare and the pre-upgrade check already proved the same seed.
    assert seed.live["controllerDataClaim"] == "pilot-data" and seed.upgrades == 1
    assert not seed.pending.exists() and ledger.read(seed.state)["current"]["revision"] == "r2"


@pytest.mark.parametrize("drift", ["different-seed", "missing-pin", "different-claim"])
def test_controller_claim_confirmation_reopens_only_the_pinned_seed(seed, drift):
    from scripts.dev import seed_recovery

    _persistent_seed(seed)
    ledger.write(seed.values, dict(seed.desired, controllerDataClaim="pilot-data"))
    seed.fail = "after"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    journal = ledger.read(seed.pending)
    if drift == "different-seed":
        seed.defaults["serverDefault"] += 1
    elif drift == "missing-pin":
        ledger.write(seed.pending, {key: value for key, value in journal.items() if key != flow.cpu.SEED})
    else:
        # A legacy preparation can have two valid pins but a different volume on each side.
        seed.candidate_values["controllerDataClaim"] = "prior-claim"
        seed.manifest = seed.manifest.replace(b"pilot-data", b"prior-claim")
        old = seed_recovery._seed_digest(seed.site, 1, *flow.cpu.snapshot(seed.site, 1))
        ledger.write(seed.pending, {**journal, flow.cpu.SEED: old})
    before = seed.pending.read_bytes()
    with pytest.raises(ValueError, match="seed|controller|PVC"):
        seed.call("confirm")
    assert seed.pending.read_bytes() == before and not seed.state.exists() and not seed.sweeps
    seed.defaults["serverDefault"] = 1
    _persistent_seed(seed)
    ledger.write(seed.pending, journal)
    seed.call("confirm")
    assert not seed.pending.exists() and seed.upgrades == 1


def test_wrong_initial_candidate_never_reserves_a_formal_slot(seed):
    seed.candidate_values["images"]["control"] = seed.candidate_values["images"]["web"]
    seed.candidate_values["releaseImageBindings"] = flow.image_bindings(seed.candidate_values)
    with pytest.raises(ValueError, match="seed"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.formal.copies and not seed.upgrades


def test_target_reached_during_preparation_does_not_count_as_our_upgrade(seed):
    seed.fail = "drift"
    with pytest.raises(ValueError, match="confirm"):
        seed.call()
    assert seed.formal.copies and seed.pending.is_file()
    assert not seed.upgrades and not seed.state.exists() and not seed.sweeps


def test_atomic_rollback_to_a_later_revision_preserves_the_pending_initial_release(seed):
    seed.fail = "atomic"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    assert seed.version == 3
    journal, copies = seed.pending.read_bytes(), deepcopy(seed.formal.copies)
    for name, revision in (("promote", "r2"), ("withdraw", "r2"), ("promote", "r4")):
        with pytest.raises(ValueError):
            seed.call(name, revision)
        assert seed.pending.read_bytes() == journal and not seed.state.exists()
        assert seed.formal.copies == copies and seed.upgrades == 1 and not seed.sweeps
