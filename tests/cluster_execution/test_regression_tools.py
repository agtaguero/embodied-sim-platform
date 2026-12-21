"""Pinned CLI members. The tests use tiny archives, never host tools or the network."""

import gzip
from hashlib import sha256
import io
import json
import tarfile
from types import SimpleNamespace

import pytest

from scripts.dev import regression_tools as tools


def archive(names, fault=None):
    data, expected = io.BytesIO(), {}
    with tarfile.open(fileobj=data, mode="w") as stream:
        for name in sorted(names):
            source = ("fixture-" + name).encode()
            member = tarfile.TarInfo("bin/" + name)
            member.size = len(source)
            if fault == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = "../original"
                member.size = 0
            expected[name] = dict(layer=0, path=member.name, sha256=sha256(source).hexdigest(), bytes=len(source))
            stream.addfile(member, io.BytesIO(source))
            if fault == "duplicate":
                stream.addfile(member, io.BytesIO(source))
        stream.addfile(tarfile.TarInfo("../unrequested"), io.BytesIO())
    raw = data.getvalue()
    return gzip.compress(raw), expected, "sha256:" + sha256(raw).hexdigest()


@pytest.mark.parametrize("fault", [None, "unknown", "alias", "link", "duplicate", "digest", "index", "payload",
                                   "manifest", "compressed", "helm", "helm-path", "reserve", "extra"])
def test_only_reviewed_members_leave_their_archives(tmp_path, monkeypatch, fault):
    root = tmp_path / "store"
    root.mkdir()
    tool = tmp_path / "tools"
    material, helm, _ = archive(["helm"])
    digest = sha256(material).hexdigest()
    path = root / "blobs/sha256" / digest[:2] / digest
    path.parent.mkdir(parents=True)
    path.write_bytes(material)
    lock = dict(schema="sim-platform-software-tools.v1", platform="linux/amd64",
                helm=dict(archive=digest, size=len(material), member="bin/helm",
                          sha256=helm["helm"]["sha256"], bytes=helm["helm"]["bytes"]))
    images = {}
    for name, entries in (("node", {"node"}), ("nginx", tools.NGINX)):
        obj, files, diff = archive(entries, fault if name == "node" else None)
        location = root / name
        location.write_bytes(obj)
        lock[name] = dict(members=files, source=name, manifest="fixture-" + name)
        images[name] = SimpleNamespace(manifest="fixture-" + name, layers=[(location, sha256(obj).hexdigest())],
                                       diff_ids=["sha256:" + "0" * 64 if fault == "digest" else diff])
    if fault == "alias":
        location.rename(root / "real")
        location.symlink_to(root / "real")
    elif fault == "unknown":
        lock["node"]["members"]["node"]["path"] = "not-here"
    elif fault == "index":
        lock["nginx"]["members"]["nginx.bin"]["layer"] = -1
    elif fault == "manifest":
        lock["node"]["manifest"] = "changed"
    elif fault == "payload":
        lock["node"]["members"]["node"]["sha256"] = "0" * 64
    elif fault == "compressed":
        images["node"].layers[0] = root / "node", "0" * 64
    elif fault == "helm":
        path.write_bytes(material[:-1] + b"x")
    elif fault == "helm-path":
        lock["helm"]["archive"] = "../untrusted"
    elif fault == "extra":
        lock["node"]["members"]["../outside"] = lock["node"]["members"].pop("node")
    raw = json.dumps(lock).encode()
    monkeypatch.setattr(tools.offline_oci, "open_inputs",
                        lambda *_: ({"known_bases": images}, SimpleNamespace(root=root)))
    monkeypatch.setattr(tools.offline_oci, "resolve_base", lambda store, ref, row: row)
    monkeypatch.setattr(tools.updates, "git", lambda *_: raw)
    monkeypatch.setattr(tools.shutil, "disk_usage", lambda _: SimpleNamespace(free=2**30))
    args = tmp_path, "revision", (tmp_path / "inputs", "checksum"), tool, int(fault == "reserve")
    if fault:
        with pytest.raises(ValueError):
            tools.stage(*args)
    else:
        result = tools.stage(*args)
        assert result == tools.identity(tmp_path, "revision")
        assert result["lock_sha256"] == sha256(raw).hexdigest()
        assert result["files"].keys() == {"helm", "node", "nginx"} | tools.NGINX
        for name, expected in result["files"].items():
            file = tool / ("lib" if name in tools.NGINX else "bin") / name
            assert file.is_file() and file.resolve() == file and file.stat().st_mode & 0o777 == 0o500
            assert sha256(file.read_bytes()).hexdigest() == expected
        assert not list(tool.rglob("*unrequested*"))
    assert not (tmp_path / "outside").exists()
