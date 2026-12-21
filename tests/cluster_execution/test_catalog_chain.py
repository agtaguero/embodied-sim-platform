"""Move a pinned additive catalog history between offline stores. No Docker or live site."""

from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import build_image_batch, build_staged_image, catalog_chain, image_handoff, review_cpu_pilot
from . import test_check_offline_build as checks, test_cpu_pilot_review as pilots
from . import test_local_main_event as events, test_site_release_plan as releases


batch, stage, pilot = checks.batch, checks.stage, pilots.pilot
site, update, station = events.site, events.update, releases.station


def export(path, inputs, args, capsys):
    assert catalog_chain.main(["--inputs", *inputs, *args, "--output", str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["sha256"] == sha256(path.read_bytes()).hexdigest()
    assert report["inputs_sha256"] == inputs[1]
    return ["--catalog-chain", str(path), report["sha256"]], report["catalog_chain"]


@pytest.fixture
def history(batch, tmp_path, capsys, monkeypatch):
    first, one = checks.extend(batch.catalog, "third")
    last, two = checks.extend(first, "fourth")
    path = tmp_path / "catalog-chain.json"
    manual = ["--extend-catalog", str(first), one, "--extend-catalog", str(last), two]
    with monkeypatch.context() as guard:
        guard.setattr(checks.check.MaterialCatalog, "blob", lambda *_: pytest.fail("unexpected payload read"))
        args, chain = export(path, (str(batch.order), batch.pin), manual, capsys)
    assert chain == [sha256(batch.catalog.read_bytes()).hexdigest(), one, two]
    assert str(tmp_path) not in path.read_text()
    return first, last, path, args, manual


def test_relocation_preserves_selected_history_and_staged_receipt(stage, history, tmp_path, monkeypatch, capsys):
    _, last, path, args, manual = history
    checks.extend(last, "newer")  # A later catalog in the same store is not selected.
    common = ["--role", "worker-data", "--python-image", stage.image.ref, "--min-free-bytes", "0"]
    original = checks.cli(stage, monkeypatch, capsys, *common, *manual, "--stage-directory", str(stage.dest))
    moved = stage.root.rename(tmp_path / "relocated store")
    stage.order = moved / stage.order.relative_to(stage.root)
    destination = tmp_path / "new-receipts"
    replay = checks.cli(stage, monkeypatch, capsys, *common, *args, "--stage-directory", str(destination))
    assert replay == original and replay["catalog_sha256"] == manual[-1]
    assert (stage.dest / "worker-data.json").read_bytes() == (destination / "worker-data.json").read_bytes()
    for i in (1, 4):
        manual[i] = str(moved / Path(manual[i]).relative_to(stage.root))
    copy = tmp_path / "repeated.json"
    export(copy, (str(stage.order), stage.pin), manual, capsys)
    assert copy.read_bytes() == path.read_bytes()


@pytest.mark.parametrize("fault,reason", [
    ("mixed", "not allowed"), ("repeated", "single --catalog-chain"), ("chain", "digest mismatch"),
    ("inputs", "bound to these inputs"), ("unsafe", "batch name"), ("missing", "ordinary manifests"),
    ("skipped", "direct additive"), ("catalog", "catalog digest mismatch"), ("rewrite", "changed earlier items"),
    ("duplicate", "Duplicate catalog chain field"),
])
def test_chain_never_substitutes_for_verification(batch, history, monkeypatch, capsys, fault, reason):
    first, last, path, args, manual = history
    data = json.loads(path.read_bytes())
    rows = data["extensions"]
    if fault == "mixed":
        args.extend(manual)
    elif fault == "repeated":
        args *= 2
    elif fault == "chain":
        path.write_bytes(path.read_bytes() + b"\n")
    elif fault == "inputs":
        batch.pin = checks.save(batch.order, batch.order.read_bytes() + b"\n")
    elif fault == "missing":
        first.unlink()
    elif fault == "catalog":
        last.write_bytes(last.read_bytes() + b"\n")
    elif fault == "duplicate":
        args[-1] = checks.save(path, b'{"schema":"ambiguous",' + path.read_bytes()[1:])
    else:
        if fault == "unsafe":
            rows[0]["batch"] = "../manifests/third"
        elif fault == "skipped":
            rows.pop(0)
        elif fault == "rewrite":
            rows[-1]["sha256"] = checks.save(last, checks.raw(dict(json.loads(last.read_bytes()), items={})))
        args[-1] = checks.save(path, checks.raw(data))
    with pytest.raises(SystemExit, match="2"):
        checks.cli(batch, monkeypatch, capsys, *args, "--role", "worker-data", "--python-image", batch.image.ref)
    assert reason in capsys.readouterr().err


def test_export_refuses_a_gap_or_overwrite(batch, history, tmp_path, capsys):
    _, _, path, _, manual = history
    original = path.read_bytes()
    command = ["--inputs", str(batch.order), batch.pin]
    target = tmp_path / "invalid.json"
    with pytest.raises(SystemExit, match="2"):
        catalog_chain.main([*command, *manual[3:], "--output", str(target)])
    assert "direct additive" in capsys.readouterr().err and not target.exists()
    with pytest.raises(SystemExit, match="2"):
        catalog_chain.main([*command, *manual, "--output", str(path)])
    assert path.read_bytes() == original
    with pytest.raises(SystemExit, match="2"):
        catalog_chain.main([*command, *manual, "--output", str(batch.order.with_name("chain.json"))])
    assert "outside sealed" in capsys.readouterr().err


def replace_history(cli, chain):
    index = cli.index("--extend-catalog")
    return [*cli[:index], *chain, *cli[index + 3:]]


def test_pinned_chain_reuses_the_identical_main_request(update, tmp_path, capsys):
    original = events.invoke(update, capsys)
    args, _ = export(tmp_path / "chain", update.options["inputs"],
                     ["--extend-catalog", *update.options["extensions"][0]], capsys)
    update.cli = replace_history(update.cli, args)
    assert events.invoke(update, capsys) == dict(original, decision="reuse", duplicate=True)
    assert update.calls == ["stage", "stage", "build", "build"]


def test_pinned_chain_matches_manual_handoff_and_release_evidence(station, tmp_path, capsys):
    options = station.options
    source, checksum = options["inputs"]
    args, _ = export(tmp_path / "chain", options["inputs"], ["--extend-catalog", *options["extensions"][0]], capsys)
    bases = [arg for key, ref in options["bases"].items() for arg in ("--" + key.lower().replace("_", "-"), ref)]
    assert image_handoff.main(["--expect-main", station.commit, "--state", str(station.path),
                               "--inputs", source, "--inputs-sha256", checksum, *bases, *args,
                               "--verify", options["handoff"][0]]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(Path(options["handoff"][0]).read_bytes())
    batch_args = replace_history(station.args, args)
    for role, staged, local, *_ in options["receipts"]:
        existing = ["--existing", *releases.pin(local)]
        batch_args.extend(existing)
        assert build_staged_image.main(["--inputs", source, checksum, *args, "--limits", *options["limits"],
                                         "--scratch-directory", str(tmp_path), "--peak-bytes", "10",
                                         "--staged", *releases.pin(staged), *existing]) == 0
        reused = json.loads(capsys.readouterr().out)
        assert reused["role"] == role and reused["decision"] == "reuse"
    assert build_image_batch.main(batch_args) == 0
    batch = json.loads(capsys.readouterr().out)
    assert batch["decision"] == "reuse" and not batch["built"]
    releases.release.main(replace_history(releases.cli(station), args))
    assert json.loads(capsys.readouterr().out) == releases.assemble(station)


def test_cpu_review_cannot_relabel_an_existing_batch_with_a_later_catalog(pilot, tmp_path, capsys):
    path, pin = checks.extend(Path(pilot["inputs"][0]).with_name("catalog.json"))
    chain, _ = export(tmp_path / "chain", pilot["inputs"], ["--extend-catalog", str(path), pin], capsys)
    args = ["--store", str(pilot["store"]), "--commit", pilot["commit"], "--max-tar-bytes", "12"]
    for key in ("inputs", "limits", "batch"):
        args.extend(["--" + key, *pilot[key]])
    for key, value in pilot["bases"].items():
        args.extend(["--" + key.lower().replace("_", "-"), value])
    for role, *files in pilot["receipts"]:
        args.extend(["--role-receipt", role, *map(str, files)])
    with pytest.raises(SystemExit, match="2"):
        review_cpu_pilot.main([*args, *chain])
    assert "base or catalog" in capsys.readouterr().err
