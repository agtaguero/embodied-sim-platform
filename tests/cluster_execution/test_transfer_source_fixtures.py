"""Move the seven source checks to a new store without a runtime or the original fixtures."""

from hashlib import sha256
import json

import pytest

from scripts.dev import build_capability_image as build, transfer_source_fixtures as kit
from . import test_regression_source_fixtures as sources


inputs = sources.inputs


def arguments(m):
    return ["--commit", m.commit, "--material-catalog", str(m.catalog[0]), "--catalog-sha256", m.catalog[1],
            "--libero", str(m.libero), "--fixture", str(m.fixture)]


def run(m, capsys, *extra):
    assert kit.main([*arguments(m), *extra]) == 0
    return json.loads(capsys.readouterr().out)


def copy(destination, preview, reserve=0):
    return ["--destination", str(destination), "--min-free-bytes", str(reserve),
            "--selection-sha256", preview["selection_sha256"]]


@pytest.mark.parametrize("inputs", ["robotwin-worker-source"], indirect=True)
def test_relocated_source_store_preserves_only_registered_inputs(inputs, tmp_path, monkeypatch, capsys):
    m = inputs
    monkeypatch.setattr(build, "ROOT", m.root)
    manifest, _ = m.catalog
    catalog = json.loads(manifest.read_bytes())
    unrelated = b"unused build input"
    digest = sha256(unrelated).hexdigest()
    path = f"blobs/sha256/{digest[:2]}/{digest}"
    sources.save(m.store / path, unrelated)
    catalog["objects"][digest] = dict(path=path, bytes=len(unrelated))
    catalog["items"]["extra"] = dict(state="cached", kind="build-input", filename="unused.tar",
                                      blob_sha256=digest, expected_sha256=digest)
    m.catalog = manifest, sources.save(manifest, json.dumps(catalog).encode())
    sources.save(m.libero / "init_files/other/0.pruned_init", b"same name outside the registered suite")
    sources.save(m.libero / "libero10-task0-init0.npz", b"unregistered observation")
    expected = sources.stage(m, tmp_path / "baseline")
    preview = run(m, capsys)
    assert not preview["copied"] and str(tmp_path) not in json.dumps(preview)
    selected = preview["selection"]
    assert selected["materials"] == expected["materials"] and digest not in selected["object_bytes"]
    assert len(selected["files"]) == 1 + 6 + 260 + 1
    assert selected["logical_bytes"] - selected["unique_bytes"] == 129 * len(b"initial")

    destination = tmp_path / "export"
    assert run(m, capsys, *copy(destination, preview)) == dict(preview, copied=True)
    root = destination.rename(tmp_path / "relocated") / "materials"
    receipt = root / "transfer.json"
    assert sha256(receipt.read_bytes()).hexdigest() == preview["selection_sha256"]
    assert json.loads(receipt.read_bytes()) == selected
    assert not any(p.is_symlink() for p in root.rglob("*"))
    assert {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} == {
        "transfer.json", *selected["files"]}
    tasks = root / selected["libero"] / "init_files/suite"
    assert (tasks / "0.pruned_init").samefile(tasks / "1.pruned_init")
    assert not (tasks / "0.pruned_init").samefile(m.libero / "init_files/suite/0.pruned_init")
    assert not manifest.samefile(root / selected["material_catalog"])

    m.store.rename(tmp_path / "store-offline")
    m.libero.rename(tmp_path / "tasks-offline")
    m.fixture.rename(tmp_path / "observation-offline")
    m.catalog = root / selected["material_catalog"], selected["materials"]["sha256"]
    m.libero = root / selected["libero"]
    m.fixture = root / selected["fixture"]
    assert sources.stage(m, tmp_path / "restaged") == expected
    assert run(m, capsys) == preview


def test_source_transfer_requires_pinned_new_output_and_space(inputs, tmp_path, monkeypatch, capsys):
    m = inputs
    monkeypatch.setattr(build, "ROOT", m.root)
    preview = run(m, capsys)
    target = tmp_path / "output"
    for extra, reason in (
        (["--destination", str(target)], "together"),
        (copy(target, dict(selection_sha256="0" * 64)), "Selection changed"),
        (copy(target, preview, reserve=2**63), "Insufficient space"),
        (copy(m.libero / "invalid", preview), "outside"),
        (copy(m.store / "invalid", preview), "outside"),
    ):
        with pytest.raises(SystemExit, match="2"):
            kit.main([*arguments(m), *extra])
        assert reason in capsys.readouterr().err
    assert not any(p.exists() for p in (target, m.libero / "invalid", m.store / "invalid"))
    m.fixture.write_bytes(b"changed")
    with pytest.raises(SystemExit, match="2"):
        kit.main([*arguments(m), *copy(target, preview)])
    assert "digest mismatch" in capsys.readouterr().err and not target.exists()


def test_duplicate_sample_changed_after_validation_blocks_publication(inputs, tmp_path, monkeypatch, capsys):
    m = inputs
    monkeypatch.setattr(build, "ROOT", m.root)
    preview = run(m, capsys)
    target = tmp_path / "output"
    original = kit.transfer._transfer

    def change_source(*args, **kwargs):
        (m.libero / "init_files/suite/99.pruned_init").write_bytes(b"changed")
        return original(*args, **kwargs)

    monkeypatch.setattr(kit.transfer, "_transfer", change_source)
    with pytest.raises(SystemExit, match="2"):
        kit.main([*arguments(m), *copy(target, preview)])
    assert "Input digest mismatch" in capsys.readouterr().err
    assert not (target / "materials").exists()
