"""Pinned release rehearsal with a synthetic READY model and simulated Helm and Job readbacks."""

from copy import deepcopy
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts.dev import check_release_model_bindings as bindings, image_promotion as promotion
from scripts.dev import plan_image_release as release, site_image_values
from . import test_site_promotion as flow


batch, stage, site, station, trial = flow.batch, flow.stage, flow.site, flow.station, flow.trial
read, write, pin = flow.ledger.read, flow.write, flow.pin
MODEL = "b" * 16
SELECTION = "release_model_qualifications"
ORIGINAL = dict(profile_id=flow.DATA, attempt_id="first", qualification_sha256="5" * 64)
NEW = dict(profile_id=flow.DATA, attempt_id="second", qualification_sha256="6" * 64)


def _config(values):
    config = values["clusterConfiguration"]
    profiles = {p["id"]: SimpleNamespace(id=p["id"], sha256=release.fingerprint(p), image=p["image"],
                                        handlers=p.get("handlers", [])) for p in config["profiles"]}
    return SimpleNamespace(profiles=profiles, routes={"inference": flow.DATA},
                           release_model_qualifications=config.get(SELECTION, {}))


def _reservation(trial, monkeypatch, *, prior=True, reserve=True):
    # The Git/OCI fixture uses two CPU images. Only the model registration and the external
    # commands are simulated here. Keep the real live-model compatibility check.
    station = trial.station
    config = trial.values["clusterConfiguration"]
    config["artifact_backend"] = "s3"
    if prior:
        config[SELECTION] = {MODEL: ORIGINAL}
    profile, = [row for row in config["profiles"] if row["id"] == flow.DATA]
    profile.update(handlers=["service.model_qualification"], model_artifact={"ref": "fixed", "sha256": "7" * 64})
    write(station.values, trial.values)
    trial.cm["data"]["cluster.json"] = json.dumps(config)
    trial.plan = flow.setup.assemble(station)
    _, trial.token = write(trial.file, trial.plan)
    target = site_image_values.derive(trial.site, station.state, trial.values, read(station.observed), trial.plan["images"])
    assert release.fingerprint(target) == trial.plan["rebuild"]["delivery"]["next_values_fingerprint"]
    target["clusterConfiguration"][SELECTION] = {MODEL: NEW}
    trial.expected_upgrade = target
    before = _config(trial.values)
    previous = before.profiles[flow.DATA]
    assert previous.image != _config(target).profiles[flow.DATA].image
    registrations = [(MODEL, "READY", previous.id, previous.sha256, previous.image)]
    trial.model_checks = []

    def verify(site, values):
        after = _config(values)
        trial.model_checks.append(deepcopy(after.release_model_qualifications))
        verified = {}
        if MODEL in after.release_model_qualifications:
            selected = after.release_model_qualifications[MODEL]
            sealed = after.profiles[flow.DATA] if selected == NEW else previous
            verified[MODEL] = (sealed.id, sealed.sha256, sealed.image)
        assert bindings.check(before, after, registrations, verified) == 1

    monkeypatch.setattr(promotion, "verify_models", verify)
    trial.ready()
    if reserve:
        trial.call("reserve")
    return dict(schema="sim-platform-site-model-receipts.v1", plan_sha256=trial.token,
                reservation_sha256=pin(trial.pending)[1] if reserve else "a" * 64,
                models={MODEL: deepcopy(NEW)})


def _options(trial, record):
    return ["--model-receipts", *write(trial.base / "renew.json", record)]


@pytest.mark.parametrize("prior", [True, False])
def test_reserved_model_renewal_preserves_site_plan_and_proof(trial, monkeypatch, prior):
    record = _reservation(trial, monkeypatch, prior=prior)
    old = pin(trial.pending), pin(trial.file), pin(trial.station.values)
    # An unchanged selection is still invalid for the newly reserved image.
    with pytest.raises(ValueError, match="Model .* (has no|still depends)"):
        trial.call("prepare")
    assert old == (pin(trial.pending), pin(trial.file), pin(trial.station.values))
    extra = _options(trial, record)
    trial.call("prepare", extra=extra)
    prepared = read(trial.pending)
    assert prepared["deliveryPlanSha256"] == trial.token
    assert prepared["deliveryModelReceiptsSha256"] == extra[-1]
    assert prepared["deliveryValuesSha256"] == release.fingerprint(trial.expected_upgrade)
    assert prepared["deliveryValuesSha256"] != trial.plan["rebuild"]["delivery"]["next_values_fingerprint"]
    assert "models" not in prepared and MODEL not in json.dumps(prepared)
    with pytest.raises(ValueError, match="original site plan"):
        trial.call("promote")
    trial.call("promote", extra=extra)
    observed = read(trial.base / "observed-r3.json")
    assert observed["deliveryModelReceiptsSha256"] == extra[-1]
    assert observed["deliveryValuesSha256"] == release.fingerprint(trial.values)
    assert trial.model_checks[-1] == {MODEL: NEW}
    assert trial.actions == ["upgrade", "readback", "sweep"]
    assert old[1:] == (pin(trial.file), pin(trial.station.values))
    trial.call("promote", extra=extra)
    assert trial.actions.count("upgrade") == 1
    with pytest.raises(ValueError, match="different site plan"):
        trial.call("promote")


@pytest.mark.parametrize("fault", [
    "no-reservation", "wrong-plan", "wrong-reservation", "modified", "expired", "other-profile",
    "reuse-attempt", "missing", "duplicate-attempt", "extra-values", "duplicate-json", "failed-readback",
])
def test_bad_model_receipts_leave_original_selection_untouched(trial, monkeypatch, fault):
    record = _reservation(trial, monkeypatch, reserve=fault != "no-reservation")
    copies = list(trial.formal.copies)
    before = pin(trial.pending) if trial.pending.exists() else None
    selected = record["models"][MODEL]
    if fault == "wrong-plan":
        record["plan_sha256"] = "9" * 64
    elif fault == "wrong-reservation":
        record["reservation_sha256"] = "9" * 64
    elif fault == "expired":
        selected.update(qualification_sha256="3" * 64)
    elif fault == "other-profile":
        selected.update(profile_id=flow.EXPORT)
    elif fault == "reuse-attempt":
        selected.update(attempt_id=ORIGINAL["attempt_id"])
    elif fault == "missing":
        record["models"] = {"f" * 16: NEW}
    elif fault == "duplicate-attempt":
        record["models"]["a" * 16] = NEW
    elif fault == "extra-values":
        record["values"] = {"images": {}}
    extra = _options(trial, record)
    renewal = trial.base / "renew.json"
    if fault == "modified":
        renewal.write_bytes(renewal.read_bytes() + b" ")
    elif fault == "duplicate-json":
        renewal.write_bytes(b'{"models": {},' + renewal.read_bytes()[1:])
        extra[-1] = pin(renewal)[1]
    elif fault == "failed-readback":
        def change_file(*args):
            renewal.write_bytes(renewal.read_bytes() + b"\n")
        monkeypatch.setattr(promotion, "verify_models", change_file)
    with pytest.raises(ValueError, match="receipt|Receipt|model|Model|Reserve|Duplicate"):
        trial.call("promote", extra=extra)
    if fault == "expired":
        assert trial.model_checks == [record["models"]]
    assert before == (pin(trial.pending) if trial.pending.exists() else None)
    assert not trial.actions and trial.formal.copies == copies and not (trial.base / "prepared-image-values.json").exists()


@pytest.mark.parametrize("action", ["confirm", "withdraw", "retry", "other-renewal"])
def test_reopen_model_release_without_rewriting_its_original_evidence(trial, monkeypatch, action):
    record = _reservation(trial, monkeypatch)
    extra = _options(trial, record)
    trial.call("prepare", extra=extra)
    before = pin(trial.pending)
    if action == "retry":
        trial.fail_upgrade = True
        with pytest.raises(subprocess.CalledProcessError):
            trial.call("promote", extra=extra)
        trial.fail_upgrade = False
        assert pin(trial.pending) == before
        trial.call("promote", extra=extra)
        assert trial.revision == 3 and not trial.pending.exists()
    elif action == "other-renewal":
        record["models"][MODEL]["attempt_id"] = "different"
        with pytest.raises(ValueError, match="original site plan"):
            trial.call("promote", extra=_options(trial, record))
        assert pin(trial.pending) == before and not trial.actions
    else:
        # Simulate a process restart without access to the original private input.
        (trial.base / "renew.json").rename(trial.base / "not-present")
        if action == "confirm":
            trial.revision = 3
            trial.values = deepcopy(trial.expected_upgrade)
        trial.call(action)
        assert not trial.pending.exists()
        if action == "confirm":
            observed = read(trial.base / "observed-r3.json")
            assert observed["deliveryModelReceiptsSha256"] == extra[-1] and "appliedChart" not in observed
        else:
            assert read(trial.station.path) == trial.station.state


def test_topology_peer_can_require_a_new_qualification_but_not_a_new_model_object():
    profile = dict(id="pair", image="sim", handlers=["service.model_qualification"],
                   topology={"policy_image": "first"}, model_artifact={"ref": "fixed", "sha256": "a" * 64})
    previous = dict(clusterConfiguration=dict(artifact_backend="s3", profiles=[profile]))
    updated = deepcopy(previous)
    replacement = {MODEL: dict(NEW, profile_id="pair")}
    with pytest.raises(ValueError, match="same changed model profile"):
        site_image_values.renew_models(previous, updated, replacement)
    peer = updated["clusterConfiguration"]["profiles"][0]
    peer["topology"]["policy_image"] = "second"
    peer["model_artifact"]["ref"] = "other"
    with pytest.raises(ValueError, match="same changed model profile"):
        site_image_values.renew_models(previous, updated, replacement)
    peer["model_artifact"]["ref"] = "fixed"
    site_image_values.renew_models(previous, updated, replacement)
    assert updated["clusterConfiguration"][SELECTION] == replacement
    assert SELECTION not in previous["clusterConfiguration"]


@pytest.mark.parametrize("action", ["promote", "confirm", "changed-baseline"])
def test_confirm_checks_late_model_registrations_against_the_previous_revision(trial, monkeypatch, action):
    record = _reservation(trial, monkeypatch)
    extra = _options(trial, record)
    before = deepcopy(trial.values)
    previous = _config(before).profiles[flow.DATA]
    late = ("a" * 16, "VALIDATING", previous.id, previous.sha256, previous.image)
    ledger_before = pin(trial.station.path)
    trial.call("prepare", extra=extra)
    if action != "promote":
        trial.revision = 3
        trial.values = deepcopy(trial.expected_upgrade)
    if action == "changed-baseline":
        before["notes"] += " changed"

    def helm_or_config(command):
        if "status" in command:
            return trial.status(command)
        if "configmap" in command:
            return dict(metadata={"uid": "worker-config"},
                        data={"cluster.json": json.dumps(trial.values["clusterConfiguration"])})
        assert "values" in command
        if "--revision" in command:
            assert command[command.index("--revision") + 1] == "2"
            return before
        return trial.values

    def verify_at_confirm(site, values, source=None):
        assert trial.revision == 3
        after = _config(values)
        # The active ConfigMap already contains the proposed profiles.
        old = _config({"clusterConfiguration": source}) if source is not None else after
        worker = after.profiles[flow.DATA]
        selected = {MODEL: (worker.id, worker.sha256, worker.image)}
        rows = [(MODEL, "READY", previous.id, previous.sha256, previous.image), late]
        return {"protectedModels": bindings.check(old, after, rows, selected)}

    monkeypatch.setattr(promotion, "live_readback", flow.release_site.live_readback)
    monkeypatch.setattr(flow.release_site, "command_json", helm_or_config)
    pods = {"api": ["ready"], "web": ["web"], "orchestrator": ["worker"]}
    monkeypatch.setattr(flow.release_site, "_chart_workloads", lambda *_: (pods, {}))
    monkeypatch.setattr(flow.release_site, "verify_models", verify_at_confirm)
    reason = "Helm settings differ" if action == "changed-baseline" else "still depends"
    with pytest.raises(ValueError, match=reason):
        if action == "promote":
            trial.call("promote", extra=extra)
        else:
            trial.call("confirm")
    assert trial.pending.exists() and pin(trial.station.path) == ledger_before
    assert not (trial.base / "observed-r3.json").exists() and "sweep" not in trial.actions


def test_model_prepare_retry_preserves_journal_changed_during_a_slow_check(trial, monkeypatch):
    extra = _options(trial, _reservation(trial, monkeypatch))
    trial.call("prepare", extra=extra)
    original = promotion.verify_models
    copies = list(trial.formal.copies)
    updated = trial.pending.read_bytes() + b" "

    def concurrent(*args):
        original(*args)
        trial.pending.write_bytes(updated)

    monkeypatch.setattr(promotion, "verify_models", concurrent)
    with pytest.raises(ValueError, match="changed"):
        trial.call("prepare", extra=extra)
    assert trial.pending.read_bytes() == updated and trial.formal.copies == copies
