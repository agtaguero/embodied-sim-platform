"""Verify cold candidate recovery without invoking the Docker engine."""

from hashlib import sha256
import json
import os
from pathlib import Path
import tarfile

import pytest

from scripts.dev import prepare_candidate_recovery as recovery
from . import test_check_candidate_store as audit


image, group = audit.image, audit.group


@pytest.fixture
def paths(group, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return (group.root, group.receipts[0], scratch, group.limit, 0)


def test_rehearsal_and_explicit_archive_restore_same_configuration_and_repeated_layers(paths, group):
    root, pair, scratch, limit, _ = paths
    check = recovery.prepare(*paths)
    assert not list(scratch.iterdir())
    assert not any(check[k] for k in ("saved", "loaded", "deleted", "deployed"))
    target = scratch / "image.tar"
    exported = recovery.prepare(*paths, output=target)
    assert exported == dict(check, saved=True)
    assert exported["archive_sha256"] == sha256(target.read_bytes()).hexdigest()
    assert exported["expanded_bytes"] == limit and exported["archive_bytes"] == target.stat().st_size
    assert exported["receipt_sha256"] == pair[1] and not (target.stat().st_mode & 0o077)
    with tarfile.open(target) as archive:
        record, = json.load(archive.extractfile("manifest.json"))
        assert record["RepoTags"] == [group.first["local_tag"]]
        assert archive.extractfile(record["Config"]).read() == group.items.config_bytes
        assert len(set(record["Layers"])) == len(group.layers) == exported["layers"]
        assert [archive.extractfile(p).read() for p in record["Layers"]] == [
            group.objects[key] for key in group.layers]
    assert recovery.candidates.review(root, [pair], limit=limit)["diff_ids_checked"]


@pytest.mark.parametrize("case", ["tag", "order", "config", "layer", "extra", "truncated", "changed-receipt"])
def test_readback_detects_drift_before_exposing_an_archive(paths, group, monkeypatch, case):
    root, pair, scratch, limit, _ = paths
    out = scratch / "never.tar"
    write = recovery.offline_docker.write_tagged_archive

    def changed(handle, *args):
        result = write(handle, *args)
        handle.flush()
        path = next(scratch.glob("*/image.tar"))
        if case == "changed-receipt":
            Path(pair[0]).write_bytes(b"{}")
        elif case == "extra":
            with tarfile.open(path, "a") as archive:
                archive.addfile(tarfile.TarInfo("other"))
        elif case == "truncated":
            os.ftruncate(handle.fileno(), 511)
        else:
            with tarfile.open(path) as archive:
                entries = archive.getmembers()
                row = entries[{"tag": -1, "order": -1, "config": 0, "layer": 2}[case]]
                data = archive.extractfile(row).read()
            if case in {"tag", "order"}:
                manifest, = json.loads(data)
                if case == "tag":
                    manifest["RepoTags"] = [manifest["RepoTags"][0].replace("web", "bad")]
                else:
                    manifest["Layers"][0], manifest["Layers"][1] = manifest["Layers"][1], manifest["Layers"][0]
                data = json.dumps([manifest], sort_keys=True).encode()
            else:
                data = bytes([data[0] ^ 1]) + data[1:]
            assert len(data) == row.size
            with path.open("r+b") as target:
                target.seek(row.offset_data)
                target.write(data)
        return result

    monkeypatch.setattr(recovery.offline_docker, "write_tagged_archive", changed)
    with pytest.raises((ValueError, tarfile.TarError)):
        recovery.prepare(*paths, output=out)
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("case", ["occupied", "symlink", "scope", "same-store", "indirect", "budget",
                                   "receipt", "short-limit", "layer", "concurrent"])
def test_recovery_never_replaces_existing_data_or_exports_unverified_inputs(paths, group, monkeypatch, case):
    root, pair, scratch, limit, reserve = paths
    target = scratch / "image.tar"
    protected = scratch.parent / "original"
    protected.write_bytes(b"preserve")
    if case == "occupied":
        target.write_bytes(b"old")
    elif case == "symlink":
        target.symlink_to(protected)
    elif case == "scope":
        target = scratch.parent / "other.tar"
    elif case == "same-store":
        scratch, target = root, root / "bad.tar"
    elif case == "indirect":
        link = scratch.parent / "link"
        link.symlink_to(scratch)
        scratch, target = link, link / target.name
    elif case == "budget":
        reserve = 2**80
    elif case == "receipt":
        pair = (pair[0], "f" * 64)
    elif case == "short-limit":
        limit -= 1
    elif case == "layer":
        layer = group.items.layers[0][0]
        layer.write_bytes(b"x" * layer.stat().st_size)
    elif case == "concurrent":
        readback = recovery.readback

        def concurrent(*args):
            readback(*args)
            target.write_bytes(b"old")

        monkeypatch.setattr(recovery, "readback", concurrent)
    with pytest.raises((ValueError, FileExistsError)):
        recovery.prepare(root, pair, scratch, limit, reserve, output=target)
    assert protected.read_bytes() == b"preserve"
    if case in {"occupied", "concurrent"}:
        assert target.read_bytes() == b"old"
    elif case == "symlink":
        assert target.is_symlink()
    else:
        assert not target.exists()


def test_cli_uses_one_pinned_receipt_and_requires_space_bounds(paths, capsys):
    root, pair, scratch, limit, _ = paths
    args = ["--store", str(root), "--receipt", str(pair[0]), pair[1], "--scratch-directory", str(scratch)]
    with pytest.raises(SystemExit):
        recovery.main(args)
    assert recovery.main([*args, "--max-tar-bytes", str(limit), "--min-free-bytes", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["receipt_sha256"] == pair[1]
