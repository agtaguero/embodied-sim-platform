"""Transfer locked build inputs into an empty disposable store, without accessing a daemon or a site."""

from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import transfer_build_inputs as transfer
from . import test_check_offline_build as checks


batch, stage = checks.batch, checks.stage


def arguments(batch):
    return ["--commit", "HEAD", "--role", "worker-data", "--python-image", batch.image.ref,
            "--inputs", str(batch.order), batch.pin]


def run(capsys, args):
    assert transfer.main(args) == 0
    return json.loads(capsys.readouterr().out)


def copy(destination, preview, reserve=0):
    return ["--destination", str(destination), "--min-free-bytes", str(reserve),
            "--selection-sha256", preview["selection_sha256"]]


def test_restage_without_source_or_unselected_blobs(stage, tmp_path, monkeypatch, capsys):
    first, one = checks.extend(stage.catalog, "third")
    extra = b"not needed by this role"
    digest = sha256(extra).hexdigest()
    path = "blobs/sha256/" + digest[:2] + "/" + digest
    checks.save(stage.root / path, extra)
    objects = json.loads(first.read_bytes())["objects"]
    objects[digest] = {"path": path, "bytes": len(extra)}
    last, two = checks.extend(first, "fourth", objects=objects)
    checks.extend(last, "fifth")
    manual = ["--extend-catalog", str(first), one, "--extend-catalog", str(last), two]
    old = checks.cli(stage, monkeypatch, capsys, "--role", "worker-data", *stage.args, *manual, "--verify-layers")
    args = arguments(stage) + manual
    with monkeypatch.context() as guard:
        original = Path.open

        def metadata_only(file, *a, **kw):
            assert file not in {stage.image.layer, stage.path}
            return original(file, *a, **kw)

        guard.setattr(Path, "open", metadata_only)
        preview = run(capsys, args)
    selection = preview["selection"]
    assert not preview["copied"] and selection["source_commit"] == stage.head
    assert selection["material_objects"] == selection["base_count"] == 1
    assert selection["catalog_chain"][1:] == [one, two]
    assert path not in selection["files"] and str(tmp_path) not in json.dumps(selection)
    destination = tmp_path / "new disk"
    result = run(capsys, args + copy(destination, preview))
    assert result == dict(preview, copied=True)
    moved = destination / "materials"
    manifest = moved / "transfer.json"
    assert sha256(manifest.read_bytes()).hexdigest() == preview["selection_sha256"]
    assert json.loads(manifest.read_bytes()) == selection
    assert not (moved / path).exists() and not (moved / "manifests/fifth").exists()
    for name, pin in selection["files"].items():
        assert sha256((moved / name).read_bytes()).hexdigest() == pin
        assert not (moved / name).samefile(stage.root / name)
    stage.root.rename(tmp_path / "unavailable")
    stage.order = moved / selection["inputs"]
    chain = ["--catalog-chain", str(moved / "catalog-chain.json"), selection["chain_file_sha256"]]
    assert run(capsys, arguments(stage) + chain) == preview
    new = checks.cli(stage, monkeypatch, capsys, "--role", "worker-data", "--python-image", stage.image.ref,
                     "--stage-directory", str(tmp_path / "restaged"), "--min-free-bytes", "0", *chain, "--verify-layers")
    assert new == old


def test_direct_manifest_copied_once_without_reusing_source_inode(batch, tmp_path, capsys):
    image = batch.image = checks.layout(batch.root, direct=True)
    order = json.loads(batch.order.read_bytes())
    batch.pin = checks.save(batch.order, checks.raw(dict(order, known_bases={image.ref: image.record})))
    args = arguments(batch)
    preview = run(capsys, args)
    destination = tmp_path / "copy"
    result = run(capsys, args + copy(destination, preview))["selection"]
    assert result["logical_bytes"] - result["unique_bytes"] == image.manifest.stat().st_size
    moved = destination / "materials"
    assert (moved / image.upstream.relative_to(batch.root)).samefile(moved / image.manifest.relative_to(batch.root))
    assert not (moved / image.upstream.relative_to(batch.root)).samefile(image.upstream)
    assert not (moved / "catalog-chain.json").exists() and result["chain_file_sha256"] is None


@pytest.mark.parametrize("fault,reason", [
    ("wheel", "digest mismatch"), ("layer", "digest mismatch"), ("missing", "invalid catalog blob"),
    ("symlink", "invalid catalog blob"), ("metadata", "Selection changed"), ("commit", "Selection changed"),
    ("insufficient", "Insufficient space"), ("mixed", "together"), ("source", "outside"),
    ("repository", "outside"), ("existing", "new absolute"), ("indirect", "new absolute"),
    ("unknown-base", "repository@sha256"), ("missing-lock", "Missing locked"), ("role", "independent build"),
])
def test_reject_incomplete_or_changed_inputs(batch, tmp_path, capsys, fault, reason):
    args = arguments(batch)
    preview = run(capsys, args)
    destination = tmp_path / "destination"
    reserve = 0
    if fault in ("wheel", "layer"):
        source = batch.path if fault == "wheel" else batch.image.layer
        source.write_bytes(b"x" * source.stat().st_size)
    elif fault == "missing":
        batch.path.unlink()
    elif fault == "symlink":
        batch.path.symlink_to(batch.path.rename(tmp_path / "outside"))
    elif fault == "metadata":
        index = batch.image.folder / "index.json"
        index.write_bytes(index.read_bytes() + b"\n")
    elif fault == "commit":
        checks.change(batch.repo, "docs/new.md")
    elif fault == "insufficient":
        reserve = 2**60
    elif fault == "source":
        destination = batch.root / "new"
    elif fault == "repository":
        destination = batch.repo / "new"
    elif fault == "existing":
        destination.mkdir()
        (destination / "keep").write_bytes(b"original")
    elif fault == "indirect":
        link = tmp_path / "indirect"
        link.symlink_to(tmp_path, target_is_directory=True)
        destination = link / "new"
    elif fault == "unknown-base":
        args.remove(batch.image.ref)
        args.remove("--python-image")
    elif fault == "missing-lock":
        doc = json.loads(batch.catalog.read_bytes())
        order = json.loads(batch.order.read_bytes())
        order["catalog_sha256"] = checks.save(batch.catalog, checks.raw(dict(doc, items={})))
        args[-1] = checks.save(batch.order, checks.raw(order))
    elif fault == "role":
        args.extend(["--role", "bench-libero"])
    options = copy(destination, preview, reserve)
    with pytest.raises(SystemExit, match="2"):
        transfer.main(args + (options[:2] if fault == "mixed" else options))
    assert reason in capsys.readouterr().err
    if fault == "existing":
        assert (destination / "keep").read_bytes() == b"original"
    elif fault in ("wheel", "layer"):
        assert not list(destination.iterdir())
    else:
        assert not destination.exists()


def test_drain_during_transfer_never_publishes_a_partial_store(batch, tmp_path, monkeypatch, capsys):
    args = arguments(batch)
    preview = run(capsys, args)
    destination = tmp_path / "partial"
    usage = transfer.shutil.disk_usage
    calls = []

    def changed_space(path):
        calls.append(path)
        info = usage(path)
        return info if len(calls) < 3 else info._replace(free=0)

    with monkeypatch.context() as patch:
        patch.setattr(transfer.shutil, "disk_usage", changed_space)
        with pytest.raises(SystemExit, match="2"):
            transfer.main(args + copy(destination, preview))
    assert "Insufficient space during transfer" in capsys.readouterr().err
    assert not list(destination.iterdir())
    assert run(capsys, args) == preview
