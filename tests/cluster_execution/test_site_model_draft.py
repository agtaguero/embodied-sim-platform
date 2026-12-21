"""Draft real orchestrator inputs from synthetic reservations, without executing any requests."""

from copy import deepcopy
import json

import pytest

from scripts.dev import plan_site_model as planner
from . import test_site_model_receipts as flow
from .test_site_promotion import DATA, EXPORT


batch, stage, site, station, trial = flow.batch, flow.stage, flow.site, flow.station, flow.trial


@pytest.fixture
def reserved(trial, monkeypatch, tmp_path_factory):
    record = flow._reservation(trial, monkeypatch)
    folder = tmp_path_factory.mktemp("model-inputs")
    trial.output = folder / "request.json"
    w = trial.station
    trial.draft = dict(site=w.settings, plan=trial.file, plan_sha256=trial.token, accepted_values=w.values,
                       expected="r2", reservation_sha256=record["reservation_sha256"], model=flow.MODEL,
                       profile=DATA, trial="trial-1", action="submit", output=trial.output)
    return trial


def _run(case, **changes):
    options = {**case.draft, **changes}
    args = []
    for key, value in options.items():
        args.extend(["--" + ("from" if key == "expected" else key.replace("_", "-")), str(value)])
    planner.main(args)


def test_draft_only_exposes_target_configuration_to_the_private_request(reserved, capsys):
    t = reserved
    pins = [t.station.path, t.pending, t.file, t.station.values, t.station.observed]
    before = [flow.pin(p) for p in pins], list(t.formal.copies)
    old = flow.read(t.station.values)["clusterConfiguration"]
    proposed = deepcopy(t.expected_upgrade["clusterConfiguration"])
    proposed[flow.SELECTION] = old[flow.SELECTION]
    assert proposed["profiles"] != old["profiles"]
    capsys.readouterr()
    for action in ("submit", "finish"):
        out = t.output.with_name(action + ".json")
        _run(t, action=action, output=out, trial="a" * 86)
        result = capsys.readouterr()
        assert not result.err and "clusterConfiguration" not in result.out and flow.MODEL not in result.out
        metadata = json.loads(result.out)
        assert metadata["action"] == action and metadata["output_sha256"] == flow.pin(out)[1]
        assert metadata["plan_sha256"] == t.token and metadata["reservation_sha256"] == flow.pin(t.pending)[1]
        assert not metadata["submitted"] and not metadata["qualified"] and not metadata["deployed"]
        assert not out.stat().st_mode & 0o077
        assert flow.read(out) == dict(model=flow.MODEL, profile=DATA, trial="a" * 86,
                                      clusterConfiguration=proposed, action=action)
    assert before == ([flow.pin(p) for p in pins], t.formal.copies)
    assert not t.actions


@pytest.mark.parametrize("fault", [
    "original", "target", "invalid-model-id", "wrong-site", "stale", "too-long", "nonprivate",
    "existing", "child", "after-prepare", "job", "different-image", "concurrent",
])
def test_draft_rejects_unpinned_or_unqualified_model_inputs(reserved, monkeypatch, capsys, fault):
    t = reserved
    opts = {}
    if fault == "original":
        opts["accepted_values"] = t.file
    elif fault == "target":
        opts["profile"] = EXPORT
    elif fault == "invalid-model-id":
        opts["model"] = "wrong"
    elif fault == "wrong-site":
        flow.write(t.station.settings, dict(t.site, namespace="changed"))
    elif fault == "stale":
        opts["reservation_sha256"] = "1" * 64
    elif fault == "too-long":
        opts["trial"] = "a" * 87
    elif fault == "nonprivate":
        folder = t.output.parent / "shared"
        folder.mkdir()
        monkeypatch.setattr(planner.os, "getuid", lambda: folder.stat().st_uid + 1)
        opts["output"] = folder / t.output.name
    elif fault == "existing":
        t.output.write_text("preserved")
    elif fault == "child":
        opts["output"] = t.base / t.output.name
    elif fault == "after-prepare":
        data = flow.read(t.pending)
        del data["qualificationOnly"]
        data["preparedBindingsDigest"] = t.plan["rebuild"]["delivery"]["bindings_digest"]
        opts["reservation_sha256"] = flow.write(t.pending, data)[1]
    elif fault in ("job", "different-image"):
        data = flow.read(t.pending)
        if fault == "job":
            data["deliveryQualifications"]["roles"][DATA]["commandSha256"] = "7" * 64
        else:
            data["current"]["images"][DATA]["source"] = "changed@sha256:" + "7" * 64
        opts["reservation_sha256"] = flow.write(t.pending, data)[1]
    elif fault == "concurrent":
        targets = planner.site_image_values.model_targets

        def change(*args):
            t.pending.write_bytes(t.pending.read_bytes() + b" ")
            return targets(*args)

        monkeypatch.setattr(planner.site_image_values, "model_targets", change)
    capsys.readouterr()
    with pytest.raises(SystemExit) as exit:
        _run(t, **opts)
    assert exit.value.code == 2
    logged = capsys.readouterr()
    assert not logged.out and flow.MODEL not in logged.err and "clusterConfiguration" not in logged.err
    if fault == "existing":
        assert t.output.read_text() == "preserved"
    else:
        assert not opts.get("output", t.output).exists()
    assert not t.actions
