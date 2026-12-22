"""Offline promotion rehearsal with real Git and OCI bytes, simulated registry, Jobs and Helm."""

import argparse
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.dev import image_promotion as promotion, plan_image_release as release
from scripts.dev import release_chart, release_helm, release_inventory as ledger, release_site, site_chart, site_delivery
from . import test_site_release_plan as setup


batch, stage, site, station = setup.batch, setup.stage, setup.site, setup.station
write, pin = setup.write, setup.pin
DATA, EXPORT = setup.flow.DATA, setup.flow.EXPORT


@pytest.mark.parametrize("tool", [
    "check_offline_build", "image_handoff", "build_image_batch", "plan_image_release", "manage_release_images",
])
def test_staging_and_publishing_commands_start_independently(tool):
    root = Path(__file__).resolve().parents[2]
    for args in (["scripts/dev/" + tool + ".py"], ["-m", "scripts.dev." + tool]):
        result = subprocess.run([sys.executable, "-B", *args, "--help"], cwd=root, check=True,
                                stdout=subprocess.PIPE, text=True)
        assert "usage:" in result.stdout


class Registry:
    def __init__(self, url):
        self.url = url
        self.index = {}
        self.copies = []

    def manifest(self, repo, name, missing=False):
        return self.index.get((repo, name)) if missing else self.index[repo, name]

    def copy(self, source, digest, repo, tag, origin=None):
        if isinstance(origin, promotion.local_image_store.StoredImage):
            assert origin.verify(2**20)["diff_ids_checked"]
        row = (origin or self).manifest(source, digest)
        assert row[0] == digest
        assert self.index.get((repo, tag), row) == row
        self.index[repo, tag] = self.index[repo, digest] = row
        self.copies.append((repo, tag, digest))

    def closure(self, repo, digest):
        assert (repo, digest) in self.index
        return {digest}


class Trial:
    def __init__(self, station):
        self.station = station
        self.base = station.path.parent
        self.site = ledger.read(station.settings)
        self.plan = setup.assemble(station)
        self.file = self.base / "site-plan.json"
        _, self.token = write(self.file, self.plan)
        self.jobs = {}
        self.pending = self.base / "pending.json"
        self.revision = 2
        self.values = ledger.read(station.values)
        self.cm = dict(metadata={"uid": "worker-config"}, data={"cluster.json": json.dumps(self.values["clusterConfiguration"])})
        self.receipts = {name: Path(sealed) for name, _, _, sealed, _ in station.options["receipts"]}
        self.registries = {self.site[key]["url"]: Registry(self.site[key]["url"]) for key in ("candidate", "formal")}
        self.formal = self.registries[self.site["formal"]["url"]]
        self.candidate = self.registries[self.site["candidate"]["url"]]
        self.commands = argparse.ArgumentParser()
        promotion.configure(self.commands.add_subparsers(dest="command", required=True))
        self.exit = 0
        self.actions = []
        self.expected_upgrade = None
        self.fail_upgrade = self.fail_readback = False

    def call(self, name, role=None, *, token=True, extra=(), source=None):
        argv = [name, "--site", str(self.station.settings)]
        if name in {"stage", "qualify", "reserve", "prepare", "promote"}:
            if token:
                argv.extend(["--plan-sha256", self.token])
            if name in {"stage", "qualify"}:
                argv.extend(["--for-plan", str(self.file), str(source or self.receipts[role])])
                if name == "stage":
                    argv.extend(["--oci-store", str(self.base / "archive")])
                else:
                    argv.extend(["--job", role])
            else:
                argv.extend([str(self.file), "--from", "r2", "--accepted-values", str(self.station.values)])
        else:
            argv.append("r3")
        args = self.commands.parse_args([*argv, *extra])
        # An unrelated catalog on the publishing checkout cannot substitute for the one pinned to the event.
        promotion.run(args, {} if token and name not in {"withdraw", "confirm"} else self.station.catalog)

    def stage(self, role):
        with redirect_stdout(StringIO()) as output:
            self.call("stage", role, extra=["--qualification-inputs"])
        inputs = json.loads(output.getvalue())
        assert inputs["role"] == role
        # Restaging alone never changes a completed Job's template.
        self.jobs.setdefault(role, inputs)
        return inputs

    def status(self, cmd):
        if cmd[0] == "helm":
            assert "status" in cmd
            return dict(version=self.revision, info={"status": "deployed"})
        assert cmd[:4] == ["kubectl", "-n", "test-jobs", "get"]
        role = cmd[5] if cmd[4] == "job" else cmd[6].split("=job-")[1].split(".")[0]
        digest = self.plan["images"][role]
        inputs = self.jobs[role]
        spec = {"containers": [{"name": "test", "image": inputs["image"], **deepcopy(self.site["qualificationCommands"][role])}]}
        annotations = inputs["annotations"]
        identity = role + "." + annotations[promotion.QUALIFICATION_STAGE][:12]
        owner = dict(name=role, uid="job-" + identity)
        if cmd[4] == "job":
            return dict(kind="Job", metadata=dict(**owner, namespace="test-jobs", labels={
                "sim-platform.io/qualification-role": role}),
                status=dict(succeeded=1, conditions=[dict(type="Complete", status="True")]),
                spec={"template": {"spec": spec, "metadata": {"annotations": annotations}}})
        status = dict(name="test", state={"terminated": {"exitCode": self.exit}}, imageID=digest)
        return {"items": [dict(metadata=dict(namespace="test-jobs", uid="pod-" + identity, annotations=annotations,
                                            ownerReferences=[dict(**owner, controller=True, kind="Job")]),
                               status=dict(phase="Succeeded", containerStatuses=[status]), spec=spec)]}

    def readback(self, site, state, formal, legacy, *, require_bindings=False, values_fingerprint=None,
                 baseline_fingerprint=None):
        if baseline_fingerprint:
            expected = (self.plan["rebuild"]["delivery"]["accepted_values_fingerprint"] if self.revision == 3
                        else release.fingerprint(self.values))
            assert baseline_fingerprint == expected
        self.actions.append("readback")
        if self.fail_readback:
            raise ValueError("Interrupted readback")
        if values_fingerprint:
            assert values_fingerprint == release.fingerprint(self.values)
        revision = state["current"]["revision"]
        assert revision == "r" + str(self.revision)
        assert not release_site.check_values(site, state, self.values, legacy)
        if self.revision == 3:
            assert all(formal.manifest("sim-platform/" + k, revision)[0] == v for k, v in self.plan["images"].items())
        return dict(ledger.read(self.station.observed), revision=revision, imageBindingsDigest=release_site.bindings_digest(
            revision, release_site.image_overlay(self.values)))

    def upgrade(self, cmd):
        self.actions.append("upgrade")
        assert self.pending.is_file()
        assert cmd[1:5] == ["-n", "workspace", "upgrade", "single"] and "--atomic" in cmd and "--wait" in cmd
        chart = Path(cmd[5])
        assert chart != self.station.repo / release_chart.CHART and (chart / "values.yaml").read_bytes() == b"{}\n"
        values = ledger.read(Path(cmd[cmd.index("--values") + 1]))
        assert values["notes"] == setup.EXAMPLE and setup.EXAMPLE not in " ".join(cmd)
        if self.expected_upgrade is None:
            assert release.fingerprint(values) == self.plan["rebuild"]["delivery"]["next_values_fingerprint"]
        else:
            assert values == self.expected_upgrade
        if self.fail_upgrade:
            raise subprocess.CalledProcessError(1, cmd)
        self.values = values
        self.revision = 3

    def ready(self):
        for role in self.receipts:
            self.stage(role)
            self.call("qualify", role)
        assert not self.pending.exists()
        assert not self.formal.copies


@pytest.fixture
def trial(station, monkeypatch):
    test = Trial(station)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(test.base))
    command = subprocess.run
    original = promotion.operate

    def operate(args, *other, **kwargs):
        if args.command == "sweep":
            assert not test.pending.exists()
            test.actions.append("sweep")
            return
        return original(args, *other, **kwargs)

    def run(cmd, **kwargs):
        if cmd[0] == "git":
            return command(cmd, **kwargs)
        assert cmd[0] == "helm" and kwargs == {"check": True}
        test.upgrade(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    def cm(cmd):
        assert cmd == ["kubectl", "-n", "workspace", "get", "configmap", "workers", "-o", "json"]
        return test.cm

    monkeypatch.setattr(promotion, "operate", operate)
    monkeypatch.setattr(promotion, "client", lambda cfg: test.registries[cfg["url"]])
    monkeypatch.setattr(promotion, "command_json", test.status)
    monkeypatch.setattr(promotion, "verify_models", lambda *args: None)
    monkeypatch.setattr(promotion, "live_readback", test.readback)
    monkeypatch.setattr(release_helm, "read", lambda settings: (test.revision, deepcopy(test.values)))
    monkeypatch.setattr(release_site, "command_json", cm)
    monkeypatch.setattr(subprocess, "run", run)
    return test


@pytest.mark.parametrize("case", ["ok", "wrong-digest", "other-main", "already-running", "unrelated-event", "auxiliary"])
def test_manual_chart_review_uses_only_the_selected_snapshot_and_own_upgrade(trial, monkeypatch, case):
    site = trial.station
    plan_file = trial.base / "manual-chart.json"
    write(plan_file, dict(revision="r3", images=trial.plan["images"]))
    digest = release_chart.identity(site.repo, site.commit, trial.site)
    choice = [site.commit, digest]
    if case == "wrong-digest":
        choice[1] = "c" * 64
    if case == "other-main":
        choice[0] = "a" * 40
    if case == "already-running":
        trial.revision = 3
    if case == "auxiliary":
        write(site.settings, dict(trial.site, releaseHelm=[{"chart": release_chart.CHART}]))
    if case == "unrelated-event":
        with pytest.raises(ValueError, match="manual"):
            trial.call("promote", extra=["--reviewed-chart", *choice])
        return
    actions = []

    def operate(args, *other, **kwargs):
        actions.append(args.command)
        if args.command == "confirm":
            assert tuple(kwargs["applied_chart"]) == tuple(choice)
        else:
            assert not kwargs.get("applied_chart")

    def upgrade(cmd):
        chart = Path(cmd[5])
        assert chart != site.repo / release_chart.CHART
        assert (chart / "values.yaml").read_bytes() == b"{}\n"
        actions.append("upgrade")

    (site.repo / release_chart.CHART / "values.yaml").write_text("not-reviewed: true\n")
    monkeypatch.setattr(promotion, "operate", operate)
    monkeypatch.setattr(trial, "upgrade", upgrade)
    args = trial.commands.parse_args(["promote", "--site", str(site.settings), str(plan_file), "--from", "r2",
                                     "--values", str(site.values), "--reviewed-chart", *choice])
    if case == "ok":
        promotion.run(args, site.catalog)
        assert actions == ["prepare", "upgrade", "confirm", "sweep"]
    else:
        with pytest.raises(ValueError, match="chart|main|Reconcile"):
            promotion.run(args, site.catalog)
        assert actions == (["prepare"] if case == "already-running" else [])


def test_cli_reports_confirmed_promotion_separately_from_cleanup(trial, monkeypatch, capsys):
    from scripts.dev import manage_release_images

    trial.ready()
    original = promotion.operate

    def operate(args, *rest, **kwargs):
        if args.command == "sweep":
            assert not trial.pending.exists()
            raise OSError("private registry location")
        return original(args, *rest, **kwargs)

    monkeypatch.setattr(promotion, "operate", operate)
    monkeypatch.setattr(sys, "argv", ["manage_release_images", "promote", "--site", str(trial.station.settings),
                                      "--plan-sha256", trial.token, str(trial.file), "--from", "r2",
                                      "--accepted-values", str(trial.station.values)])
    capsys.readouterr()
    with pytest.raises(SystemExit) as failure:
        manage_release_images.main()
    assert failure.value.code == 3
    assert json.loads(capsys.readouterr().err) == {
        "operation": "promote", "revision": "r3", "confirmed": True, "cleanup": "incomplete", "retry": "sweep",
    }
    assert ledger.read(trial.station.path)["current"]["revision"] == "r3"
    assert not trial.pending.exists() and trial.actions == ["upgrade", "readback"]


def test_one_site_delivery_follows_the_original_batch_through_retries(trial):
    for name in ("stage", "qualify", "reserve", "prepare", "promote"):
        with pytest.raises(ValueError, match="Pin|pinned"):
            trial.call(name, DATA, token=False)
    trial.ready()
    original = pin(trial.station.path)
    trial.call("reserve")
    assert ledger.read(trial.pending)["qualificationOnly"] is True
    trial.call("prepare")
    with pytest.raises(ValueError, match="already prepared"):
        trial.call("reserve")
    assert pin(trial.station.path) == original
    journal = ledger.read(trial.pending)
    assert journal["deliveryPlanSha256"] == trial.token and setup.EXAMPLE not in json.dumps(journal)
    (trial.station.repo / release_chart.CHART / "values.yaml").write_text("unreviewed: true")
    trial.call("promote")
    assert trial.actions == ["upgrade", "readback", "sweep"]
    assert not trial.pending.exists() and not (trial.base / "prepared-image-values.json").exists()
    result = ledger.read(trial.station.path)
    assert result["rollback"] == trial.station.state["current"] and result["current"]["revision"] == "r3"
    proof = site_chart.accepted(trial.station.repo, trial.base, result["current"])
    assert proof["source_commit"] == trial.station.commit
    assert proof["chart_sha256"] == release_chart.identity(trial.station.repo, trial.station.commit, trial.site)
    assert set(result) == {"current", "rollback"} and trial.plan["images"] == release_site.records(result)
    assert all(v["source_commit"] == trial.station.commit for v in result["current"]["images"].values())
    assert ledger.read(trial.base / "observed-r3.json")["deliveryPlanSha256"] == trial.token
    count = len(trial.formal.copies)
    trial.call("promote")
    assert len(trial.formal.copies) == count
    assert trial.actions[-2:] == ["readback", "sweep"] and trial.actions.count("upgrade") == 1
    trial.file.write_bytes(trial.file.read_bytes() + b"\n")
    trial.token = pin(trial.file)[1]
    with pytest.raises(ValueError, match="different site plan"):
        trial.call("promote")


@pytest.mark.parametrize("target", ["site", "observed", "legacy", "ledger", "plan", "receipt", "chart", "move",
                                    "pause", "digest", "manual"])
def test_no_candidate_on_mismatched_build_or_site(trial, target):
    station = trial.station
    if target in {"site", "observed", "ledger", "plan", "receipt"}:
        path = dict(site=station.settings, observed=station.observed, ledger=station.path, plan=trial.file,
                    receipt=trial.receipts[DATA])[target]
        path.write_bytes(path.read_bytes() + b" ")
    elif target == "legacy":
        write(trial.base / "legacy-bindings.json", {"unrelated": {}})
    elif target == "move":
        setup.flow.materials.change(station.repo, "docs/other.md")
    elif target == "pause":
        site_delivery.pause(trial.base, "withdraw", "r3")
    else:
        if target == "chart":
            trial.plan["rebuild"]["delivery"]["chart_sha256"] = "0" * 64
        elif target == "digest":
            trial.plan["images"][DATA] = trial.plan["images"][EXPORT]
        else:
            del trial.plan["rebuild"]["delivery"]
        _, trial.token = write(trial.file, trial.plan)
    with pytest.raises(ValueError):
        trial.call("stage", DATA)
    assert not trial.candidate.copies and not trial.pending.exists()


def test_reissued_plan_cannot_relabel_an_old_job_or_overwrite_its_proof(trial):
    original = trial.stage(DATA)
    trial.call("qualify", DATA)
    key = promotion.proof_path(trial.base, DATA, trial.plan["images"][DATA])
    previous = key.read_bytes()
    trial.file.write_bytes(trial.file.read_bytes() + b"\n")
    trial.token = pin(trial.file)[1]
    assert trial.token != original["annotations"][promotion.QUALIFICATION_PLAN]
    trial.call("stage", DATA)
    with pytest.raises(ValueError, match="qualification plan"):
        trial.call("qualify", DATA)
    assert key.read_bytes() == previous and not trial.formal.copies


def test_same_plan_restage_requires_a_fresh_job_and_preserves_previous_proof(trial, capsys):
    with pytest.raises(ValueError, match="qualification-inputs"):
        trial.call("stage", DATA, token=False, extra=["--qualification-inputs"])
    assert not trial.candidate.copies
    trial.call("stage", DATA)
    image = capsys.readouterr().out.strip()
    first = trial.stage(DATA)
    candidate = promotion._candidate_path(trial.site, ledger.read(trial.receipts[DATA]))
    staged = ledger.read(candidate)
    assert first == dict(role=DATA, image=image, annotations={
        "sim-platform.io/qualification-plan-sha256": trial.token,
        "sim-platform.io/qualification-stage-sha256": release.fingerprint(staged),
    })
    trial.call("qualify", DATA)
    key = promotion.proof_path(trial.base, DATA, trial.plan["images"][DATA])
    previous = key.read_bytes()
    assert trial.stage(DATA) == first
    write(candidate, dict(staged, retireLocal=True))
    second = trial.stage(DATA)
    assert first["annotations"][promotion.QUALIFICATION_STAGE] != second["annotations"][promotion.QUALIFICATION_STAGE]
    with pytest.raises(ValueError, match="qualification staging"):
        trial.call("qualify", DATA)
    assert key.read_bytes() == previous and not trial.formal.copies
    trial.jobs[DATA] = second
    trial.call("qualify", DATA)
    proof = ledger.read(key)
    assert proof["qualificationStageSha256"] == proof["stagedRecordSha256"] == release.fingerprint(ledger.read(candidate))
    assert proof["jobUID"] != json.loads(previous)["jobUID"] and proof["podUID"] != json.loads(previous)["podUID"]


@pytest.mark.parametrize("fault", ["proof", "stage-proof", "retired", "replaced", "during-job"])
def test_qualification_requires_the_same_staging_record_and_plan(trial, monkeypatch, fault):
    trial.stage(DATA)
    key = promotion.proof_path(trial.base, DATA, trial.plan["images"][DATA])
    candidate = promotion._candidate_path(trial.site, ledger.read(trial.receipts[DATA]))
    stage = ledger.read(candidate)
    if fault == "during-job":
        def changed(command):
            result = trial.status(command)
            if "pods" in command:
                write(candidate, dict(stage, retireLocal=True))
            return result

        monkeypatch.setattr(promotion, "command_json", changed)
        with pytest.raises(ValueError, match="Stage|staging"):
            trial.call("qualify", DATA)
        assert not key.exists()
        return
    trial.call("qualify", DATA)
    trial.stage(EXPORT)
    trial.call("qualify", EXPORT)
    if fault in {"proof", "stage-proof"}:
        # Legacy proofs lacked one or both Job annotations.
        record = ledger.read(key)
        record.pop("qualificationPlanSha256" if fault == "proof" else "qualificationStageSha256")
        write(key, record)
    elif fault == "retired":
        write(candidate, dict(stage, retireLocal=True))
    else:
        write(candidate, dict(stage, staged=stage["staged"] + 1))
    with pytest.raises(ValueError, match="qualification|staging|Stage"):
        trial.call("reserve")
    assert not trial.formal.copies and not trial.pending.exists()


def test_no_proof_for_an_unstaged_build_or_unsuccessful_qualification(trial):
    with pytest.raises(FileNotFoundError):
        trial.call("qualify", DATA)
    trial.stage(DATA)
    trial.exit = 1
    with pytest.raises(ValueError, match="successful exit"):
        trial.call("qualify", DATA)
    with pytest.raises(FileNotFoundError):
        trial.call("prepare")
    trial.exit = 0
    trial.call("qualify", DATA)
    trial.stage(EXPORT)
    trial.call("qualify", EXPORT)
    key = promotion.proof_path(trial.base, DATA, trial.plan["images"][DATA])
    write(key, dict(ledger.read(key), deliveryPlanSha256="7" * 64))
    with pytest.raises(ValueError, match="qualification"):
        trial.call("reserve")
    assert not trial.formal.copies and not trial.pending.exists()


@pytest.mark.parametrize("fault", ["cm", "cm-data", "prior", "values", "next", "observed", "binding", "revision", "move"])
def test_live_or_private_settings_stale_before_tag_publication(trial, fault, monkeypatch):
    trial.ready()
    if fault in {"next", "binding"}:
        key = "next_values_fingerprint" if fault == "next" else "bindings_digest"
        trial.plan["rebuild"]["delivery"][key] = ("sha256:" if fault == "binding" else "") + "9" * 64
        _, trial.token = write(trial.file, trial.plan)
    elif fault == "cm":
        trial.cm["metadata"]["uid"] += "-another"
    elif fault == "cm-data":
        trial.cm["data"]["cluster.json"] = "{}"
    elif fault == "prior":
        trial.values["replicas"] = 3
    elif fault == "values":
        trial.station.values.write_bytes(trial.station.values.read_bytes() + b"\n")
    elif fault == "revision":
        trial.revision += 1
    elif fault == "observed":
        trial.station.observed.write_text("{}")
    else:
        monkeypatch.setattr(promotion, "verify_models", lambda *_: setup.flow.materials.change(
            trial.station.repo, "docs/during-preparation.md"))
    with pytest.raises(ValueError):
        trial.call("promote")
    assert trial.actions == [] and not trial.formal.copies and not trial.pending.exists()


@pytest.mark.parametrize("fault", ["new-plan", "manual", "missing", "other-site", "manual-values"])
def test_only_the_identical_pinned_plan_can_complete_a_reservation(trial, fault):
    trial.ready()
    trial.call("reserve")
    if fault == "missing":
        row = ledger.read(trial.pending)
        del row["deliverySiteSha256"]
        write(trial.pending, row)
    if fault == "other-site":
        trial.station.settings.write_bytes(trial.station.settings.read_bytes() + b" ")
    previous = pin(trial.pending)
    count = len(trial.formal.copies)
    if fault == "new-plan":
        trial.file.write_bytes(trial.file.read_bytes() + b"\n")
        trial.token = pin(trial.file)[1]
    if fault == "manual":
        del trial.plan["rebuild"]["delivery"]
        write(trial.file, trial.plan)
    with pytest.raises(ValueError):
        if fault in {"manual", "manual-values"}:
            args = ["prepare", "--site", str(trial.station.settings), "--from", "r2", "--values",
                    str(trial.station.values), str(trial.file)]
            if fault == "manual-values":
                args.extend(["--plan-sha256", trial.token])
            promotion.run(trial.commands.parse_args(args), trial.station.catalog)
        else:
            trial.call("prepare")
    assert trial.actions == [] and pin(trial.pending) == previous and count == len(trial.formal.copies)


@pytest.mark.parametrize("before", ["copies", "upgrade", "primary"])
def test_pending_journal_survives_branch_advance_until_reconciled(trial, before, monkeypatch):
    trial.ready()
    original = pin(trial.station.path)
    if before == "primary":
        def changed(*args, **kwargs):
            setup.flow.materials.change(trial.station.repo, "docs/after-consumers.md")
        monkeypatch.setattr(promotion.release_helm, "apply", changed)
    else:
        copy = trial.formal.copy

        def interrupt(*args, **kwargs):
            copy(*args, **kwargs)
            if len(trial.formal.copies) == (1 if before == "copies" else 2):
                setup.flow.materials.change(trial.station.repo, "docs/new-main.md")

        monkeypatch.setattr(trial.formal, "copy", interrupt)
    with pytest.raises(ValueError, match="main"):
        trial.call("promote")
    assert len(trial.formal.copies) == (1 if before == "copies" else 2)
    assert trial.pending.exists() and pin(trial.station.path) == original and not trial.actions
    with pytest.raises(ValueError, match="main"):
        trial.call("promote")
    trial.call("withdraw")
    assert pin(trial.station.path) == original and not trial.pending.exists()
    with pytest.raises(ValueError, match="paused"):
        site_delivery.epoch(trial.base)


@pytest.mark.parametrize("command", ["reserve", "prepare", "promote"])
def test_withdrawn_tag_collision_precedes_any_journal_or_copy(trial, command):
    trial.ready()
    original = pin(trial.station.path)
    role = sorted(trial.receipts)[-1]
    destination = "sim-platform/" + role
    # A withdrawn upgrade can leave an immutable tag for the next Helm revision.
    target = (destination, "r3")
    conflict = ("sha256:" + "f" * 64, "old", b"immutable")
    assert conflict[0] != trial.plan["images"][role]
    trial.formal.index[target] = conflict
    before = trial.formal.index.copy()
    prepared = trial.base / "prepared-image-values.json"
    assert not prepared.exists()
    with pytest.raises(ValueError, match="Immutable release tag.*r3"):
        trial.call(command)
    assert not trial.pending.exists() and not prepared.exists() and not trial.actions
    assert trial.formal.index == before and not trial.formal.copies and pin(trial.station.path) == original
    # Simulate separate approved reconciliation of the orphan in this in-memory registry.
    del trial.formal.index[target]
    trial.call("reserve")
    assert trial.pending.exists() and trial.formal.index[target][0] == trial.plan["images"][role]
    trial.call("prepare")
    assert prepared.is_file() and pin(trial.station.path) == original


def test_tag_changed_after_reservation_preserves_original_pending(trial):
    trial.ready()
    trial.call("reserve")
    pending = pin(trial.pending)
    previous = trial.formal.copies.copy()
    repo, tag, _ = previous[-1]
    # The site writer lock cannot prevent an independent registry change.
    trial.formal.index[repo, tag] = ("sha256:" + "d" * 64, "foreign", b"other")
    with pytest.raises(ValueError, match="Immutable release tag"):
        trial.call("prepare")
    assert pin(trial.pending) == pending and trial.formal.copies == previous
    assert not (trial.base / "prepared-image-values.json").exists() and not trial.actions


def test_failed_atomic_upgrade_preserves_accepted_slots_and_requires_reconciliation(trial):
    trial.ready()
    original = pin(trial.station.path)
    trial.fail_upgrade = True
    with pytest.raises(subprocess.CalledProcessError):
        trial.call("promote")
    assert trial.pending.exists() and original == pin(trial.station.path)
    assert trial.actions == ["upgrade"] and not (trial.base / "observed-r3.json").exists()
    trial.call("withdraw")
    assert original == pin(trial.station.path) and not trial.pending.exists() and trial.revision == 2
    with pytest.raises(ValueError, match="paused"):
        trial.call("promote")


@pytest.mark.parametrize("fault", ["both", "missing", "arguments", "proof"])
def test_site_qualification_checks_the_planned_program_not_just_matching_pods(trial, monkeypatch, fault):
    trial.stage(DATA)
    path = promotion.proof_path(trial.base, DATA, trial.plan["images"][DATA])
    if fault == "proof":
        trial.ready()
        proof = ledger.read(path)
        proof["qualificationCommandSha256"] = "0" * 64
        write(path, proof)
        with pytest.raises(ValueError, match="qualification"):
            trial.call("prepare")
        assert not trial.pending.exists() and not trial.formal.copies
        return
    original = promotion.command_json

    def change_both(argv):
        result = original(argv)
        spec = result["spec"]["template"] if "spec" in result else result["items"][0]
        check = spec["spec"]["containers"][0]
        if fault == "both":
            check.update(command=["/bin/true"], args=[])
        elif fault == "missing":
            check.pop("command", None)
            check.pop("args", None)
        else:
            check["args"] = ["--help"]
        return result

    monkeypatch.setattr(promotion, "command_json", change_both)
    with pytest.raises(ValueError, match="qualification command"):
        trial.call("qualify", DATA)
    assert not path.exists() and not trial.formal.copies


@pytest.mark.parametrize("fault", ["commit", "rollback", "during-readback", "removed-binding", "lost-receipt"])
def test_standalone_confirm_rechecks_the_original_prepared_delivery(trial, monkeypatch, fault):
    trial.ready()
    before = pin(trial.station.path)
    trial.fail_readback = True
    with pytest.raises(ValueError, match="Interrupted"):
        trial.call("promote")
    trial.fail_readback = False
    assert trial.revision == 3 and trial.pending.is_file()
    observed = trial.base / "observed-r3.json"

    def change():
        if fault == "lost-receipt":
            (trial.base / "prepared-site-journal.json").unlink()
            return
        pending = ledger.read(trial.pending)
        if fault == "rollback":
            pending["rollback"] = None
        elif fault == "removed-binding":
            for key in ("deliveryPlanSha256", "deliverySiteSha256", "deliveryValuesSha256"):
                pending.pop(key)
        else:
            pending["current"]["images"][DATA]["source_commit"] = "a" * 40
        write(trial.pending, pending)

    if fault == "during-readback":
        readback = promotion.live_readback

        def edit_after_readback(*args, **kwargs):
            result = readback(*args, **kwargs)
            change()
            return result

        monkeypatch.setattr(promotion, "live_readback", edit_after_readback)
    else:
        change()
    with pytest.raises(ValueError, match="journal|prepared|changed"):
        trial.call("confirm")
    assert trial.pending.is_file() and pin(trial.station.path) == before
    assert not observed.exists() and trial.actions.count("upgrade") == 1


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("fault", [None, "missing", "tamper", "stripped", "changed", "pods"])
def test_confirm_preserves_sealed_readback_across_ledger_write(trial, monkeypatch, fault, when):
    trial.ready()
    write_record = ledger.write
    seal = trial.base / "prepared-site-journal.json"

    def lost(path, value):
        if path != trial.station.path or when == "after":
            write_record(path, value)
        if path == trial.station.path:
            raise OSError("interrupted " + when + " commit")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "write", lost)
        with pytest.raises(OSError, match=when + " commit"):
            trial.call("promote")
    interrupted = pin(trial.station.path)
    assert ledger.read(trial.station.path)["current"]["revision"] == ("r2" if when == "before" else "r3")
    assert trial.pending.is_file() and seal.is_file()
    observed = trial.base / "observed-r3.json"
    saved = ledger.read(observed)
    original = pin(observed)
    assert ledger.read(seal)["observed"] == original[1]
    assert saved["appliedChart"]["source_commit"] == trial.plan["rebuild"]["delivery"]["evidence"]["source_commit"]
    if fault == "missing":
        observed.unlink()
    elif fault == "tamper":
        saved["appliedChart"]["readback_sha256"] = "1" * 64
        ledger.write(observed, saved)
    elif fault == "stripped":
        saved.pop("appliedChart")
        ledger.write(observed, saved)
    elif fault in {"changed", "pods"}:
        def changed(*args, **kwargs):
            value = trial.readback(*args, **kwargs)
            if fault == "changed":
                value["configMapUID"] += "-replaced"
            else:
                value["readyPods"]["api"] = ["replacement-pod"]
            return value
        monkeypatch.setattr(promotion, "live_readback", changed)
    if fault in {"missing", "tamper", "stripped", "changed"}:
        before = pin(observed) if observed.exists() else None
        with pytest.raises(ValueError, match="chart|readback"):
            trial.call("confirm")
        assert trial.pending.is_file() and seal.is_file()
        assert pin(trial.station.path) == interrupted and trial.actions.count("upgrade") == 1
        assert (pin(observed) if observed.exists() else None) == before
        return
    pending = ledger.read(trial.pending)
    trial.call("confirm")
    assert pin(observed) == original
    assert ledger.read(trial.station.path) == {key: pending[key] for key in ("current", "rollback")}
    assert ledger.read(trial.base / "last-promoted.json") == "r3"
    if when == "after":
        assert pin(trial.station.path) == interrupted
    assert trial.actions.count("upgrade") == 1
    assert not trial.pending.exists() and not seal.exists()


@contextmanager
def interrupted_cleanup(trial, monkeypatch, interruption):
    seal = trial.base / "prepared-site-journal.json"
    unlink = Path.unlink

    def interrupt(path, *args, **kwargs):
        if (path == trial.pending and interruption == "before-pending"
                or path == seal and interruption == "before-receipt"):
            raise OSError("interrupted cleanup")
        unlink(path, *args, **kwargs)
        if path == trial.pending and interruption == "after-pending":
            raise OSError("interrupted cleanup")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt)
        with pytest.raises(OSError, match="interrupted cleanup"):
            yield
    assert seal.is_file()
    assert trial.pending.exists() == (interruption == "before-pending")


@pytest.mark.parametrize("interruption", ["before-pending", "after-pending", "before-receipt"])
def test_confirm_finishes_cleanup_before_the_next_manual_promotion(trial, monkeypatch, interruption):
    trial.ready()
    seal = trial.base / "prepared-site-journal.json"
    with interrupted_cleanup(trial, monkeypatch, interruption):
        trial.call("promote")
    assert trial.revision == 3
    observed, accepted = pin(trial.base / "observed-r3.json"), pin(trial.station.path)
    with pytest.raises(ValueError, match="pending|journal"):
        site_delivery.accepted_ledger(trial.station.path)
    trial.call("confirm")
    assert site_delivery.accepted_ledger(trial.station.path)[1] == accepted[1]
    assert (observed, accepted) == (pin(trial.base / "observed-r3.json"), pin(trial.station.path))
    assert not trial.pending.exists() and not seal.exists()
    assert not (trial.base / "prepared-image-values.json").exists()

    # A subsequent manual upgrade must not inherit the prior automatic receipt.
    site = trial.station
    plan = trial.base / "manual.json"
    values = trial.base / "manual-values.json"
    write(plan, dict(revision="r4", images=trial.plan["images"]))
    write(values, trial.values)

    def upgrade(command):
        assert "upgrade" in command and trial.pending.is_file()
        trial.actions.append("upgrade")
        trial.revision = 4

    monkeypatch.setattr(trial, "upgrade", upgrade)
    args = trial.commands.parse_args(["promote", "--site", str(site.settings), str(plan), "--from", "r3",
                                     "--values", str(values)])
    promotion.run(args, site.catalog)
    assert ledger.read(site.path)["current"]["revision"] == "r4"
    assert trial.actions.count("upgrade") == 2 and not trial.pending.exists()


@pytest.mark.parametrize("interruption", ["before-pending", "after-pending"])
def test_withdraw_cleanup_preserves_accepted_revision_and_pause(trial, monkeypatch, interruption):
    trial.ready()
    trial.call("prepare")
    accepted = pin(trial.station.path)
    with interrupted_cleanup(trial, monkeypatch, interruption):
        trial.call("withdraw")
    if trial.pending.exists():
        trial.call("withdraw")
    else:
        args = trial.commands.parse_args(["confirm", "--site", str(trial.station.settings), "r2"])
        promotion.run(args, trial.station.catalog)
    assert not trial.pending.exists() and pin(trial.station.path) == accepted
    assert not (trial.base / "prepared-site-journal.json").exists()
    assert ledger.read(trial.base / "delivery.json")["action"] == "withdraw"


@pytest.mark.parametrize("command", ["reserve", "prepare", "promote"])
def test_orphaned_receipt_blocks_publication_before_copy_or_upgrade(trial, command):
    trial.ready()
    seal = trial.base / "prepared-site-journal.json"
    ledger.write(seal, dict(pending="a" * 64, before="b" * 64, observed="c" * 64))
    saved = pin(seal), pin(trial.station.path)
    with pytest.raises(ValueError, match="journal|receipt"):
        trial.call(command)
    assert saved == (pin(seal), pin(trial.station.path))
    assert not trial.pending.exists() and not trial.formal.copies and not trial.actions
    assert not (trial.base / "prepared-image-values.json").exists()


@pytest.mark.parametrize("fault", ["receipt", "overlay", "readback", "ledger", "legacy"])
def test_cleanup_retry_keeps_unrecognized_evidence(trial, monkeypatch, fault):
    trial.ready()
    seal = trial.base / "prepared-site-journal.json"
    overlay = trial.base / "prepared-image-values.json"
    observed = trial.base / "observed-r3.json"
    with interrupted_cleanup(trial, monkeypatch, "after-pending"):
        trial.call("promote")
    if fault == "receipt":
        ledger.write(seal, dict(ledger.read(seal), before="a" * 64))
    elif fault == "legacy":
        prior = ledger.read(seal)
        ledger.write(seal, {k: prior[k] for k in ("before", "pending", "observed")})
    else:
        path = {"overlay": overlay, "readback": observed, "ledger": trial.station.path}[fault]
        path.write_bytes(path.read_bytes() + b" ")
    files = (seal, overlay, observed, trial.station.path)
    before = list(map(pin, files))
    with pytest.raises(ValueError, match="journal|receipt"):
        trial.call("confirm")
    assert list(map(pin, files)) == before and not trial.pending.exists()
    assert trial.actions.count("upgrade") == 1 and "sweep" not in trial.actions


def test_reconcile_after_live_success_and_lost_response_does_not_roll_the_same_images_twice(trial):
    trial.ready()
    original = pin(trial.station.path)
    trial.fail_readback = True
    with pytest.raises(ValueError, match="Interrupted"):
        trial.call("promote")
    assert pin(trial.station.path) == original and trial.pending.exists() and trial.revision == 3
    trial.fail_readback = False
    with pytest.raises(ValueError, match="Reconcile pending"):
        trial.call("promote")
    assert trial.actions == ["upgrade", "readback"]
    setup.flow.materials.change(trial.station.repo, "docs/later.md")
    trial.call("confirm")
    assert not trial.pending.exists() and release_site.records(ledger.read(trial.station.path)) == trial.plan["images"]
    assert trial.actions.count("upgrade") == 1 and "sweep" not in trial.actions
    assert "appliedChart" not in ledger.read(trial.base / "observed-r3.json")


def test_confirm_reads_back_more_than_image_digests(station, monkeypatch):
    settings = ledger.read(station.settings)
    original = ledger.read(station.values)
    live = dict(original, changed_replica_count=True)

    def check(cmd):
        if "status" in cmd:
            return {"info": {"status": "deployed"}, "version": 2}
        assert "values" in cmd
        return live

    monkeypatch.setattr(release_site, "command_json", check)
    with pytest.raises(ValueError, match="settings"):
        release_site.live_readback(settings, station.state, None, values_fingerprint=release.fingerprint(original))


@pytest.mark.parametrize("when", ["publish", "last", "observe"])
def test_reject_mutated_journal_even_when_the_plan_digest_matches(trial, when, monkeypatch):
    trial.ready()
    original = pin(trial.station.path)
    owner = promotion if when == "observe" else trial.formal
    operation = "live_readback" if when == "observe" else "copy"
    apply = getattr(owner, operation)

    def replace(*args, **kwargs):
        result = apply(*args, **kwargs)
        if when == "last" and len(trial.formal.copies) < 2:
            return result
        current = ledger.read(trial.pending)
        current["current"]["images"][DATA]["source_commit"] = "a" * 40
        write(trial.pending, current)
        return result

    monkeypatch.setattr(owner, operation, replace)
    with pytest.raises(ValueError, match="changed"):
        trial.call("prepare" if when == "last" else "promote")
    assert trial.pending.is_file() and pin(trial.station.path) == original and "sweep" not in trial.actions
    assert trial.revision == (3 if when == "observe" else 2)


def test_release_keeps_each_qualification_after_candidate_retirement(trial):
    trial.ready()
    original = {role: ledger.read(promotion.proof_path(trial.base, role, digest))
                for role, digest in trial.plan["images"].items()}
    trial.call("reserve")
    frozen = ledger.read(trial.pending)["deliveryQualifications"]
    assert frozen["revision"] == "r3" and frozen["planSha256"] == trial.token
    assert frozen["roles"].keys() == trial.receipts.keys()
    for role, row in frozen["roles"].items():
        source = original[role]
        assert row == dict(manifest=source["digest"], jobUID=source["jobUID"],
                           pods={source["podUID"]: source["imageID"]},
                           commandSha256=source["qualificationCommandSha256"],
                           stageSha256=source["stagedRecordSha256"],
                           proofSha256=release.fingerprint(source), sealedSha256=pin(trial.receipts[role])[1])
    encoded = json.dumps(frozen)
    assert all(key not in encoded for key in ("test-jobs", "/app/check", str(trial.base), "receipt", "images.invalid"))
    trial.call("prepare")
    assert ledger.read(trial.pending)["deliveryQualifications"] == frozen
    trial.call("promote")
    for role, digest in trial.plan["images"].items():
        promotion.proof_path(trial.base, role, digest).unlink(missing_ok=True)
    saved = trial.base / "observed-r3.json"
    accepted = ledger.read(saved)
    assert accepted["deliveryQualifications"] == frozen
    trial.call("promote")
    current = ledger.read(trial.station.path)["current"]
    earlier = site_chart.baseline(trial.station.repo, trial.base, current)
    assert earlier["observed_sha256"] == pin(saved)[1]
    # Another revision can restore the same images without inventing a fresh Job.
    next_state = dict(current, revision="r5")
    observed = {k: v for k, v in accepted.items() if k not in {"appliedChart", "deliveryQualifications"}
                and not k.startswith("delivery")}
    observed["revision"] = "r5"
    site_chart.restored(trial.station.repo, trial.base, next_state, observed, current, earlier, executed=True)
    assert observed["deliveryQualifications"] == frozen
    assert "deliveryPlanSha256" not in observed
    accepted["deliveryQualifications"]["roles"][DATA]["manifest"] = "sha256:" + "a" * 64
    write(saved, accepted)
    with pytest.raises(ValueError, match="qualification"):
        site_chart.rollback_target(trial.station.repo, trial.base, current, None)


def test_changed_job_after_reservation_does_not_replace_the_frozen_proof(trial):
    trial.ready()
    trial.call("reserve")
    old = pin(trial.pending)
    path = promotion.proof_path(trial.base, DATA, trial.plan["images"][DATA])
    proof = ledger.read(path)
    proof["jobUID"] += "-replaced"
    write(path, proof)
    with pytest.raises(ValueError, match="qualification"):
        trial.call("prepare")
    assert old == pin(trial.pending) and not trial.actions


def test_standalone_confirmation_retains_the_prepared_job_after_interruption(trial):
    trial.ready()
    trial.fail_readback = True
    with pytest.raises(ValueError, match="Interrupted"):
        trial.call("promote")
    snapshot = ledger.read(trial.pending)["deliveryQualifications"]
    trial.fail_readback = False
    trial.call("confirm")
    saved = trial.base / "observed-r3.json"
    assert ledger.read(saved)["deliveryQualifications"] == snapshot
    assert trial.actions.count("upgrade") == 1
    current = ledger.read(trial.station.path)["current"]
    assert site_chart.baseline(trial.station.repo, trial.base, current) is None
    prior = site_chart.rollback_target(trial.station.repo, trial.base, current, None)
    assert prior["observed_sha256"] == pin(saved)[1]
    observed = {"revision": "r5"}
    site_chart.restored(trial.station.repo, trial.base, dict(current, revision="r5"), observed, current, prior,
                        executed=True)
    assert observed == {"revision": "r5", "deliveryQualifications": snapshot, "rollbackChartReview": "r3"}
