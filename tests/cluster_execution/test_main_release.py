"""One local notification through a two-role update. The Docker byte stream is synthetic."""

from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from scripts.dev import local_main_event, site_release_plan
from . import test_site_release_plan as plans, test_verified_main_event as verified

batch, stage, site, update = verified.batch, verified.stage, verified.site, verified.update
station, workstation = plans.station, verified.workstation
pin, write = plans.pin, plans.write
flow = plans.flow


@pytest.fixture
def delivery(station, workstation, tmp_path, monkeypatch):
    assert station is workstation
    w = station
    w.store = tmp_path / "independent-store"
    w.store.mkdir()
    w.limit = tmp_path / "store-limits.json"
    w.limits = dict(max_unique_bytes=2**20, max_role_unique_bytes=2**20, max_layouts=2, max_role_layouts=1)
    write(w.limit, w.limits)
    w.saved = []
    real = subprocess.Popen

    def export(cmd, **kwargs):
        if list(cmd[:3]) != ["docker", "image", "save"]:
            return real(cmd, **kwargs)
        key = cmd[3]
        w.saved.append(key)
        row = SimpleNamespace(receipt={"local_id": key}, objects=w.contents[key])
        stream = flow.oci.streamed(row)
        return nullcontext(SimpleNamespace(stdout=stream, wait=lambda: 0))

    monkeypatch.setattr(subprocess, "Popen", export)
    return w


def flags(w):
    return ["--prepare-release", str(w.store), "--store-limits", *pin(w.limit),
            "--max-tar-bytes", str(2**20), "--store-min-free-bytes", "0",
            "--site", *pin(w.settings), "--accepted-values", *pin(w.values),
            "--observed-sha256", pin(w.observed)[1]]


def test_one_notification_builds_seals_and_prepares_a_pinned_plan(delivery, capsys):
    w = delivery
    original = {p: pin(p) for p in (w.settings, w.values, w.path, w.observed)}
    first = verified.call(w, capsys, "--build", *flags(w))
    assert first["decision"] == "built" and first["regression"] == "passed" and not first["deployed"]
    prepared = first["prepared_release"]
    assert prepared["sealed"] == sorted([flow.DATA, flow.EXPORT]) and not prepared["reused"]
    assert len(w.saved) == 2 and not prepared["qualified"] and not prepared["published"]
    saved = Path(first["work"]) / "release"
    output = saved / "plan-r3.json"
    assert pin(output)[1] == prepared["plan_sha256"] and prepared["revision"] == "r3"
    plan = json.loads(output.read_bytes())
    assert plans.EXAMPLE not in output.read_text() and str(w.path.parent) not in output.read_text()
    site_release_plan.verify_binding(w.repo, w.state, plan)
    site_release_plan.check_source(w.repo, w.path, plan)
    proof = plan["rebuild"]["delivery"]["evidence"]
    assert proof["main_result_sha256"] == first["main_completion"][0]
    assert set(proof["receipts"]) == {flow.DATA, flow.EXPORT}
    for role, record in proof["receipts"].items():
        assert record["sealed_sha256"] == pin(saved / (role + ".json"))[1]
    before = {p: (p.stat().st_ino, pin(p)) for p in saved.iterdir()}
    repeat = verified.call(w, capsys, "--build", *flags(w), *verified.base.extend_unrelated(w))
    assert repeat["duplicate"] and repeat["event_id"] == first["event_id"]
    assert repeat["decision"] == "reuse" and repeat["regression"] == "reused"
    assert repeat["prepared_release"]["reused"] == prepared["sealed"]
    assert repeat["prepared_release"]["plan_sha256"] == prepared["plan_sha256"]
    assert not repeat["prepared_release"]["sealed"] and len(w.saved) == 2
    assert w.calls.count("build") == 2 and len(w.executed) == 1
    assert original == {p: pin(p) for p in original}
    assert before == {p: (p.stat().st_ino, pin(p)) for p in saved.iterdir()}
    assert not w.path.with_name("pending.json").exists()


def test_main_resume_preserves_failed_intent_and_seals_the_verified_receipts(delivery, capsys, monkeypatch):
    w = delivery
    original = subprocess.run

    def interrupt(cmd, **kwargs):
        if "--expected-stage-sha256" in cmd and flow.EXPORT in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        return original(cmd, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", interrupt)
        with pytest.raises(SystemExit):
            verified.call(w, capsys, "--build", *flags(w))
    capsys.readouterr()
    checkpoint, = w.scratch.glob("main-*/built/.batch-progress-0001")
    intent = checkpoint.parent / (flow.EXPORT + ".json")
    assert json.loads(intent.read_bytes())["blockers"] == ["missing-build-receipt"]
    originals = {path: pin(path) for path in checkpoint.parent.iterdir()}
    assert not w.saved and w.calls == ["stage", "stage", "build"]
    finished = verified.call(w, capsys, "--build", "--resume", *pin(checkpoint), *flags(w))
    assert finished["regression"] == "reused" and finished["decision"] == "built"
    assert finished["prepared_release"]["sealed"] == [flow.DATA, flow.EXPORT]
    plan = json.loads((Path(finished["work"]) / "release/plan-r3.json").read_bytes())
    site_release_plan.verify_binding(w.repo, w.state, plan)
    assert plan["rebuild"]["delivery"]["evidence"]["main_result_sha256"] == finished["main_completion"][0]
    again = verified.call(w, capsys, "--build", *flags(w))
    assert again["prepared_release"]["plan_sha256"] == finished["prepared_release"]["plan_sha256"]
    assert {path: pin(path) for path in checkpoint.parent.iterdir()} == originals
    assert len(w.saved) == 2 and len(w.executed) == 1 and w.calls == ["stage", "stage", "build", "build"]


def test_partial_request_and_cache_only_never_begin_a_release(delivery, capsys):
    for args in (["--build", "--prepare-release", str(delivery.store)],
                 ["--cache-only", "1", *flags(delivery)], flags(delivery),
                 ["--build", *flags(delivery), "--prepare-release", str(delivery.scratch)]):
        with pytest.raises(SystemExit):
            verified.call(delivery, capsys, *args)
        capsys.readouterr()
    assert not delivery.calls and not delivery.saved and not delivery.executed
    assert not list(delivery.store.iterdir())


def test_full_layout_budget_holds_the_entire_batch_then_reuses_it(delivery, capsys):
    w = delivery
    write(w.limit, dict(w.limits, max_layouts=1))
    with pytest.raises(SystemExit):
        verified.call(w, capsys, "--build", *flags(w))
    assert "max_layouts" in capsys.readouterr().err
    assert not w.saved and not list(w.store.iterdir())
    write(w.limit, w.limits)
    resumed = verified.call(w, capsys, "--build", *flags(w))
    assert resumed["decision"] == "reuse" and len(w.saved) == 2
    assert w.calls.count("build") == 2 and len(w.executed) == 1


def test_resuming_after_an_export_failure_keeps_the_first_receipt(delivery, monkeypatch, capsys):
    w = delivery
    seal = flow.store.seal

    def interrupt(*args, **kwargs):
        if w.saved:
            raise OSError("export interrupted")
        return seal(*args, **kwargs)

    monkeypatch.setattr(flow.store, "seal", interrupt)
    with pytest.raises(SystemExit):
        verified.call(w, capsys, "--build", *flags(w))
    assert "export interrupted" in capsys.readouterr().err
    saved, = w.scratch.glob("main-*/release/*.json")
    assert saved.stem == flow.DATA
    before = pin(saved)
    monkeypatch.setattr(flow.store, "seal", seal)
    result = verified.call(w, capsys, "--build", *flags(w))
    assert result["prepared_release"]["reused"] == [flow.DATA]
    assert result["prepared_release"]["sealed"] == [flow.EXPORT]
    assert len(w.saved) == 2 and pin(saved) == before and len(w.executed) == 1


@pytest.mark.parametrize("resource", ["site", "observed", "accepted_values", "qualification"])
def test_missing_authority_rejected_before_export(delivery, capsys, resource):
    w = delivery
    if resource == "qualification":
        settings = flow.ledger.read(w.settings)
        del settings["qualificationCommands"][flow.EXPORT]
        write(w.settings, settings)
    args = flags(w)
    if resource != "qualification":
        key = "--observed-sha256" if resource == "observed" else "--" + resource.replace("_", "-")
        args[args.index(key) + (1 if resource == "observed" else 2)] = "a" * 64
    with pytest.raises(SystemExit):
        verified.call(w, capsys, "--build", *args)
    assert not w.saved and not list(w.store.iterdir())


@pytest.mark.parametrize("fault", ["missing", "control", "worker", "cluster", "reserved", "invalid", "pull"])
def test_qualification_target_checked_before_export_and_reusable_after_correction(delivery, capsys, fault):
    w = delivery
    settings, values = flow.ledger.read(w.settings), flow.ledger.read(w.values)
    changed = dict(settings)
    if fault == "missing":
        del changed["qualificationNamespace"]
    elif fault == "worker":
        write(w.values, dict(values, workloadNamespace=changed["qualificationNamespace"]))
    elif fault == "cluster":
        cluster = dict(values["clusterConfiguration"], namespace=changed["qualificationNamespace"])
        write(w.values, dict(values, clusterConfiguration=cluster))
    elif fault == "pull":
        changed["candidate"] = dict(settings["candidate"], pull="unqualified")
    else:
        changed["qualificationNamespace"] = {"control": settings["namespace"], "reserved": "kube-system",
                                             "invalid": "bad.name"}[fault]
    write(w.settings, changed)
    with pytest.raises(SystemExit):
        verified.call(w, capsys, "--build", *flags(w))
    error = capsys.readouterr().err
    assert plans.EXAMPLE not in error and ("qualification" in error or "registry" in error)
    assert not w.saved and not list(w.store.iterdir()) and not list(w.scratch.glob("main-*/release/*.json"))
    write(w.settings, settings)
    write(w.values, values)
    resumed = verified.call(w, capsys, "--build", *flags(w))
    assert resumed["decision"] == "reuse" and len(w.saved) == 2
    assert w.calls.count("build") == 2 and len(w.executed) == 1


@pytest.mark.parametrize("resource", ["plan", "receipt", "blob"])
def test_replay_rechecks_the_complete_archive_without_repairing_changes(delivery, capsys, resource):
    w = delivery
    result = verified.call(w, capsys, "--build", *flags(w))
    path = Path(result["work"]) / "release"
    if resource == "blob":
        entry = flow.store.StoredImage(w.store, flow.ledger.read(path / (flow.DATA + ".json")))
        target = entry.image.layers[0][0]
        original = target.read_bytes()
        target.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    else:
        target = path / ("plan-r3.json" if resource == "plan" else flow.DATA + ".json")
        target.write_bytes(b"{}")
    changed = pin(target)
    with pytest.raises(SystemExit):
        verified.call(w, capsys, "--build", *flags(w))
    assert changed == pin(target) and len(w.saved) == 2
    assert not w.path.with_name("pending.json").exists()


def test_mixed_existing_and_new_build_receipts_keep_the_original_paths(delivery, capsys):
    w = delivery
    local = w.path.parent / "built" / (flow.DATA + ".json")
    receipt = flow.ledger.read(local)
    w.tags[receipt["local_tag"]] = receipt["local_id"]
    before = pin(local)
    result = verified.base.invoke(w, capsys, "--existing", *before, *flags(w))
    assert result["decision"] == "built" and len(w.saved) == 2 and w.calls.count("build") == 1
    assert before == pin(local)
    assert not (Path(result["work"]) / "built" / local.name).exists()
    assert (Path(result["work"]) / "release" / "plan-r3.json").is_file()


def test_site_change_during_verification_does_not_publish_a_plan(delivery, capsys, monkeypatch):
    w = delivery
    review = local_main_event.main_release.candidates.review

    def change(*args, **kwargs):
        result = review(*args, **kwargs)
        w.path.write_bytes(w.path.read_bytes() + b" ")
        return result

    monkeypatch.setattr(local_main_event.main_release.candidates, "review", change)
    with pytest.raises(SystemExit):
        verified.call(w, capsys, "--build", *flags(w))
    assert not list(w.scratch.glob("main-*/release/plan-*"))
    assert len(w.saved) == 2 and not w.path.with_name("pending.json").exists()
