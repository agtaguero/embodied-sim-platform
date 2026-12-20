"""Initial promotion with real sealed pilot receipts, a simulated seed and no live consumers."""

from argparse import Namespace
from copy import deepcopy
from pathlib import Path
import subprocess

import pytest

from scripts.dev import image_promotion as flow, release_inventory as ledger, review_cpu_pilot
from . import test_cpu_pilot_review as initial, test_site_promotion


batch, stage, pilot = initial.batch, initial.stage, initial.pilot


class Seed:
    def __init__(self, base, pilot):
        self.site = dict(namespace="test-system", release="test", helm=["helm"], timeout="1m",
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
        self.reviewed = review_cpu_pilot.review(**pilot)["plan"]
        repo = pilot["root"]
        if initial.build.git(repo, "branch", "--show-current") != "main":
            initial.build.git(repo, "branch", "main")
        self.catalog = ledger.read(repo / initial.completed.single.updates.CATALOG)
        pins = {}
        for role, _, _, source, _ in pilot["receipts"]:
            rec = ledger.read(Path(source))
            name, digest, recipe = flow.check_receipt(rec, self.catalog)
            assert name == role
            self.candidate.index["sim-platform-build/" + role, digest] = (digest, None, b"{}")
            uid = "pod-" + role
            # Only the external Job readback is simulated. proposed() still checks the build and its Git inputs.
            proof = dict(role=role, digest=digest, recipe=recipe, podUID=uid, jobUID="job-" + role,
                         imageID=digest, receipt=rec, container=role, podImages={uid: digest})
            dest = flow.proof_path(base, role, digest)
            dest.parent.mkdir(parents=True)
            ledger.write(dest, proof)
            pins[role] = flow.pin("formal.invalid", role, digest)
        worker = pins.pop("worker-data")
        self.desired = dict(images=pins, clusterConfiguration={"profiles": [dict(id="cpu", image=worker)]})
        ledger.write(self.values, self.desired)
        self.live = None

    def call(self, name="promote", revision="r2"):
        ledger.write(self.plan, dict(self.reviewed, revision=revision))
        flow.run(Namespace(command=name, site=self.path, expected="none", plan=self.plan, values=self.values,
                           revision=revision), self.catalog)

    def helm(self, cmd):
        assert cmd[:3] == ["helm", "-n", "test-system"]
        if self.version is None:
            raise subprocess.CalledProcessError(1, cmd)
        if cmd[3:5] == ["get", "values"]:
            assert self.fail == "atomic" and cmd[-1] in {"1", "3"}
            return {"values": "original seed"}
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
        return dict(legacyBindings={}, imageBindingsDigest=flow.bindings_digest(revision, flow.image_overlay(self.live)))


@pytest.fixture
def seed(pilot, tmp_path, monkeypatch):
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
    return seed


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
    external = {"0/infra/Deployment/worker/containers/app": seed.desired["images"]["control"]}
    ledger.write(seed.values, dict(seed.desired, releaseWorkloadImages=external))
    with pytest.raises(ValueError, match="auxiliary"):
        seed.call("reserve")
    assert not seed.pending.exists() and not seed.prepared.exists() and not seed.state.exists()
    assert not seed.formal.copies and not seed.checks and not seed.upgrades and not seed.sweeps


def test_failed_before_upgrade_can_retry_the_same_plan_from_an_unchanged_seed(seed):
    seed.call("reserve")
    seed.fail = "before"
    with pytest.raises(subprocess.CalledProcessError):
        seed.call()
    assert seed.pending.is_file() and seed.prepared.is_file() and not seed.state.exists()
    seed.fail = None
    seed.call()
    accepted = ledger.read(seed.state)
    assert accepted["current"]["revision"] == "r2" and accepted["rollback"] is None
    assert flow.records(accepted) == seed.reviewed["images"] and not seed.pending.exists()
    assert seed.upgrades == 2 and seed.sweeps == 1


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
    seed.call("confirm")
    assert not seed.pending.exists() and ledger.read(seed.state)["current"]["revision"] == "r2"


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
