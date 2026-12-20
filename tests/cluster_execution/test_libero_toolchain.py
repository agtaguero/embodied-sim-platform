"""Use tiny package fixtures. No probe, package manager, build backend or downloaded tool is run."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import tarfile

import pytest

from scripts.dev import libero_toolchain as tool


def bundle(names):
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for key, path, content in names:
            member = tarfile.TarInfo(path)
            member.mode = 0o555 if key == "programs" else 0o444
            if key == "link":
                member.type, member.linkname = tarfile.SYMTYPE, "other"
            member.size = len(content)
            archive.addfile(member, BytesIO(content))
    return buffer.getvalue()


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    base = tmp_path / "system"
    base.mkdir()
    monkeypatch.setattr(tool, "SYSTEM_ROOT", base)
    pin = tool.locked()
    files, entries = [], []
    for group in sorted(tool.GROUPS):
        path = "usr/" + group + "/input"
        data = group.encode()
        (base / group).write_bytes(data)
        files.append((group, path, base / group))
        entries.append((group, path, data))
        pin["groups"][group] = tool._summary({path: [len(data), sha256(data).hexdigest()]})
    archive = bundle(entries)
    pin["archive"] = {"sha256": sha256(archive).hexdigest(), "bytes": len(archive)}
    monkeypatch.setattr(tool, "_inputs", lambda: reversed(files))
    return pin, tmp_path / "kit.tar", tmp_path / "stage", files, archive


def test_kit_reconstructs_after_host_inputs_are_unavailable(tiny, monkeypatch, capsys):
    pin, pack, root, files, archive = tiny
    result = tool.prepare(pin, capture=pack, reserve=0)
    assert pack.read_bytes() == archive and result["files"] == 6 and result["captured"]
    monkeypatch.setattr(tool, "_inputs", lambda: pytest.fail("used host compiler"))
    monkeypatch.setattr(tool, "locked", lambda: pin)
    tool.main(["--archive", str(pack)])
    assert not json.loads(capsys.readouterr().out)["staged"]
    tool.main(["--archive", str(pack), "--stage", str(root), "--min-free-bytes", "0"])
    report = json.loads(capsys.readouterr().out)
    assert report["staged"] and not any(report[k] for k in ("captured", "executed", "installed", "enrolled"))
    for key, path, source in files:
        target = root / path
        assert target.read_bytes() == source.read_bytes() and not target.samefile(source)
        assert bool(target.stat().st_mode & 0o100) == (key == "programs")
    assert pack.read_bytes() == archive


@pytest.mark.parametrize("fault", ["wrong-file", "changed", "wrong-group", "missing", "duplicate", "outside",
                                   "alias", "exists", "relative", "no-budget", "short", "two", "stage"])
def test_no_new_archive_when_inputs_or_destination_differ(tiny, fault):
    pin, pack, root, files, _ = tiny
    args = dict(capture=pack, reserve=0)
    key, path, source = files[0]
    if fault == "wrong-file":
        pin["archive"]["sha256"] = "f" * 64
    elif fault == "changed":
        source.write_bytes(b"x" * source.stat().st_size)
    elif fault == "wrong-group":
        pin["groups"][key]["sha256"] = "a" * 64
    elif fault == "missing":
        files.pop()
    elif fault == "duplicate":
        files.append(files[0])
    elif fault == "outside":
        other = root.with_suffix(".txt")
        other.write_bytes(source.read_bytes())
        files[0] = key, path, other
    elif fault == "alias":
        pack.symlink_to(source)
    elif fault == "exists":
        pack.write_bytes(b"existing")
    elif fault == "relative":
        args.update(capture=Path("kit.tar"))
    elif fault == "no-budget":
        del args["reserve"]
    elif fault == "short":
        args["reserve"] = 2**60
    elif fault == "two":
        args.update(archive=pack)
    else:
        args.update(stage=root)
    before = pack.read_bytes() if pack.exists() else None
    with pytest.raises(ValueError):
        tool.prepare(pin, **args)
    assert not root.exists() and (pack.read_bytes() if pack.exists() else None) == before


@pytest.mark.parametrize("fault", ["truncated", "appended", "changed", "symlink", "output", "zero", "reserve"])
def test_wrong_archive_or_existing_stage_never_writes_members(tiny, fault):
    pin, pack, root, _, archive = tiny
    opts = dict(archive=pack, stage=root, reserve=0)
    pack.write_bytes({"truncated": archive[:-1], "appended": archive + b"x",
                      "changed": b"x" + archive[1:]}.get(fault, archive))
    if fault == "symlink":
        opts["archive"] = pack.with_suffix(".alias")
        opts["archive"].symlink_to(pack)
    elif fault == "output":
        root.mkdir()
    elif fault == "zero":
        opts["reserve"] = -1
    elif fault == "reserve":
        opts["reserve"] = 2**60
    with pytest.raises(ValueError):
        tool.prepare(pin, **opts)
    assert not root.exists() or not list(root.iterdir())


@pytest.mark.parametrize("name", ["../escape", "/target", "x//y", "x/./a", "x\\y", "link", "twice"])
def test_invalid_tar_structure_never_touches_the_stage(tmp_path, name):
    dest = tmp_path / "output"
    rows = [("link" if name == "link" else "file", name, b"")] * (2 if name == "twice" else 1)
    with pytest.raises(ValueError):
        tool._stage(bundle(rows), dest, len(rows))
    assert not os.path.lexists(dest)


@pytest.mark.parametrize("key", ["compiler", "version", "role", "target", "schema", "make"])
def test_changed_target_requires_its_own_measurement(key):
    data = tool.locked()
    data[key] = "other"
    with pytest.raises(ValueError, match="target"):
        tool.locked(lambda path: json.dumps(data).encode())
