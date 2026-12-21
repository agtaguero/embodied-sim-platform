"""Small synthetic Kit packages exercise offline staging without any NVIDIA binaries."""

import gzip
from hashlib import sha1, sha256
from io import BytesIO
import json
import os
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from scripts.dev import prepare_robodojo_kit as kit


def zipped(entries):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for name, mode, content in entries:
            member = ZipInfo(name)
            member.external_attr = mode << 16
            archive.writestr(member, content, compress_type=ZIP_DEFLATED)
    return data.getvalue()


def install_fixture(root, row, data):
    (root / row["filename"]).write_bytes(data)
    row.update(bytes=len(data), sha256=sha256(data).hexdigest())


def package_fixture(root, package_id, pin):
    identity, metadata = package_id.split("+")
    name, version = identity.rsplit("-", 1)
    pip = package_id == kit.PIP
    target = dict(platform=["linux-x86_64"], python=["cp311"])
    target.update({"kitHash": ["69cbf6ad"]} if pip else {"config": ["release"], "kit": ["107.3.3"]})
    url = pin["archive"]["url"]
    path = url.replace("https:", "http:") if pip else url
    record = dict(name=name, id=identity, packageId=package_id, version=version, metadata=metadata, target=target,
                  archivePath=path, publish=dict(date=41))
    index = (package_id + " " + json.dumps({"package": record})).encode()
    registry = {"files": {f"packages/{name}.json": sha1(index, usedforsecurity=False).hexdigest()[:16]}}
    install_fixture(root, pin["index"], gzip.compress(index))
    install_fixture(root, pin["registry"], gzip.compress(json.dumps(registry).encode()))

    original = '[package.publish]\ndate = 23\nbuildNumber = "test"\n'
    for key, (value,) in target.items():
        if key != "kitHash":
            original += f'[package.target.{key}]\n0 = "{value}"\n'
    targets = "\n    [package.target]\n" + "".join(
        f'\n        [package.target.{key}]\n            0 = "{value}"\n' for key, (value,) in target.items())
    publish = '\n    [package.publish]\n        date = 41\n        buildNumber = "test"\n'
    expected = f'\n[package]\n    archivePath = "{path}"\n' + (publish + targets if pip else targets + publish)
    release, directory, link = stat.S_IFREG | 0o644, stat.S_IFDIR | 0o755, stat.S_IFLNK | 0o777
    entries = [
        ("config/", directory, b""),
        ("config/extension.toml", release, b"[package]\n" if pip else b'[package]\nversion="2.4.31"'),
        (kit.GENERATED, release, original.encode()),
        ("PACKAGE-LICENSES/", directory, b""),
        (f"PACKAGE-LICENSES/{name}-LICENSE.md", release, b"fixture"),
        ("test", stat.S_IFREG | 0o755, b"sample"),
    ]
    if not pip:
        entries += [("bin/", directory, b""), (kit.SONAME, link, b"libtinyxml2.so.8.0.0"),
                    (kit.LIBRARY, release, b"fixture-library")]
    install_fixture(root, pin["archive"], zipped(entries))
    rows = []
    for filename, mode, data in sorted(entries):
        if filename.endswith("/"):
            rows.append(dict(path=filename[:-1], mode=0o755, directory=True))
            continue
        if filename == kit.GENERATED:
            data = expected.encode()
        if filename == kit.SONAME:
            mode, data = release, b"fixture-library"
        rows.append(dict(path=filename, mode=stat.S_IMODE(mode), bytes=len(data), sha256=sha256(data).hexdigest()))
    directories = sum("directory" in item for item in rows)
    raw = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    pin["output"] = dict(files=len(rows) - directories, directories=directories,
                         bytes=sum(i.get("bytes", 0) for i in rows), inventory_sha256=sha256(raw).hexdigest())
    return entries


@pytest.fixture()
def releases(tmp_path, monkeypatch):
    root = tmp_path / "sources"
    root.mkdir()
    document = json.loads(kit.LOCK.read_bytes())
    entries = {k: package_fixture(root, k, v) for k, v in document["extensions"].items()}
    monkeypatch.setattr(kit, "LOCK", tmp_path / "test.lock.json")
    kit.LOCK.write_text(json.dumps(document))
    return root, document, entries


@pytest.mark.parametrize("change", ["valid", "tamper", "extra", "missing", "writable", "link"])
def test_pod_checks_the_materialized_kit_inventory(releases, tmp_path, monkeypatch, change):
    from types import SimpleNamespace
    from local_platform.robodojo import kit as runtime

    inputs, locked, _ = releases
    lock = tmp_path / runtime.LOCK
    lock.parent.mkdir(parents=True)
    lock.write_bytes(kit.LOCK.read_bytes())
    folder = runtime.extension_directory(tmp_path)
    folder.parent.mkdir(parents=True)
    receipt = kit.prepare(inputs, output=folder)
    expected = {name: row["output"] for name, row in locked["extensions"].items()}
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=0 if change == "writable" else os.ST_RDONLY))
    target = folder / kit.URDF / "config/extension.toml"
    if change == "tamper":
        target.write_bytes(b"x" * target.stat().st_size)
    elif change == "extra":
        (folder / "unlisted").mkdir()
    elif change in {"missing", "link"}:
        target.rename(tmp_path / "old")
        if change == "link":
            target.symlink_to(tmp_path / "old")
    if change != "valid":
        with pytest.raises(ValueError, match="Kit"):
            runtime.verify_extensions(tmp_path, tmp_path)
        return
    assert runtime.verify_extensions(tmp_path, tmp_path) == {
        "lock_sha256": receipt["lock_sha256"], "extensions": expected}
    assert runtime.subpath(tmp_path) == "robodojo-kit/" + receipt["lock_sha256"] + "/3"


def test_offline_check_stage_and_compare(releases, tmp_path, capsys):
    root, lock, _ = releases
    (root / "unrelated.txt").write_bytes(b"ignored")
    result = kit.prepare(root)
    assert not result["directory_checked"] and not result["output_created"]
    destination = tmp_path / "3"
    kit.main(["--inputs", str(root), "--output", str(destination)])
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["directory_checked"] and receipt["output_created"] and not receipt["release_eligible"]
    assert receipt["extensions"] == {key: v["output"] for key, v in lock["extensions"].items()}
    assert {p.name for p in destination.iterdir()} == {kit.URDF, kit.PIP}
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    alias = destination / kit.URDF / kit.SONAME
    assert not alias.is_symlink() and not alias.samefile(alias.with_name("libtinyxml2.so.8.0.0"))
    assert alias.read_bytes() == b"fixture-library"
    generated = (destination / kit.PIP / kit.GENERATED).read_text()
    assert 'archivePath = "http://' in generated and '0 = "69cbf6ad"' in generated
    assert 'date = 41' in generated and 'buildNumber = "test"' in generated
    before = {p: p.lstat().st_mtime_ns for p in destination.rglob("*")}
    check = kit.prepare(root, verify=destination)
    assert check["directory_checked"] and not check["output_created"]
    assert before == {p: p.lstat().st_mtime_ns for p in destination.rglob("*")}


@pytest.mark.parametrize("change", ["digest", "size", "url", "index", "target", "duplicate", "output", "schema"])
def test_untrusted_sources_or_output_never_publish(releases, tmp_path, change):
    root, doc, _ = releases
    pin = doc["extensions"][kit.PIP]
    if change == "digest":
        pin["archive"]["sha256"] = "0" * 64
    elif change == "size":
        pin["archive"]["bytes"] = kit.ARCHIVE_LIMIT + 1
    elif change == "url":
        pin["index"]["url"] = "https://example.invalid/releases"
    elif change == "output":
        pin["output"]["inventory_sha256"] = "1" * 64
    elif change == "schema":
        doc["schema"] = "unsupported"
    else:
        original = gzip.decompress((root / pin["index"]["filename"]).read_bytes())
        data = original + b"\n" + original if change == "duplicate" else original.replace(b"cp311\"", b"cp312\"")
        install_fixture(root, pin["index"], gzip.compress(data))
        if change != "index":
            key = "packages/omni.kit.pip_archive.json"
            registry = {"files": {key: sha1(data, usedforsecurity=False).hexdigest()[:16]}}
            install_fixture(root, pin["registry"], gzip.compress(json.dumps(registry).encode()))
    kit.LOCK.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        kit.prepare(root, output=tmp_path / "3")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sources", "test.lock.json"]


@pytest.mark.parametrize("change", ["parent", "absolute", "backslash", "symlink", "alias", "fifo",
                                    "version", "member_size", "expanded_size", "count", "index_size"])
def test_malformed_or_oversized_releases(releases, tmp_path, monkeypatch, change):
    root, doc, entries = releases
    items = entries[kit.URDF]
    if change in ("parent", "absolute", "backslash"):
        attack = {"parent": "../escaped", "absolute": "/escaped", "backslash": "dir\\escaped"}[change]
        items.append((attack, stat.S_IFREG | 0o644, b"forbidden"))
    elif change in ("symlink", "fifo"):
        items.append(("bad", (stat.S_IFLNK if change == "symlink" else stat.S_IFIFO) | 0o777, b"test"))
    elif change == "alias":
        items[-2] = (kit.SONAME, stat.S_IFLNK | 0o777, b"../../test")
    elif change == "version":
        items[1] = (items[1][0], items[1][1], b'[package]\nversion="2.4.30"')
    elif change == "member_size":
        monkeypatch.setattr(kit, "MEMBER_LIMIT", 12)
    elif change == "expanded_size":
        monkeypatch.setattr(kit, "EXPANDED_LIMIT", 123)
    elif change == "count":
        monkeypatch.setattr(kit, "ENTRY_LIMIT", 3)
    else:
        install_fixture(root, doc["extensions"][kit.URDF]["registry"], gzip.compress(b"x" * (kit.INDEX_LIMIT + 1)))
    install_fixture(root, doc["extensions"][kit.URDF]["archive"], zipped(items))
    kit.LOCK.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="Kit (archive|link|library|extension|index)|Invalid Kit"):
        kit.prepare(root, output=tmp_path / "3")
    assert not (tmp_path / "escaped").exists() and not (tmp_path / "3").exists()


@pytest.mark.parametrize("change", ["content", "mode", "missing", "extra", "root", "link", "hardlink", "directory"])
def test_verification_rejects_changed_installed_tree(releases, tmp_path, change):
    root, _, _ = releases
    destination = tmp_path / "3"
    kit.prepare(root, output=destination)
    item = destination / kit.PIP / "test"
    if change == "content":
        item.write_bytes(b"sample"[::-1])
    elif change == "mode":
        item.chmod(0o644)
    elif change == "missing":
        item.unlink()
    elif change == "extra":
        (item.parent / "unknown").mkdir()
    elif change == "root":
        (destination / "unknown").touch()
    elif change == "link":
        item.unlink()
        item.symlink_to(destination / kit.URDF / "test")
    elif change == "hardlink":
        os.link(item, tmp_path / "other")
    else:
        config = item.parent / "config"
        config.rename(tmp_path / "saved")
        config.symlink_to(tmp_path / "saved", target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        kit.prepare(root, verify=destination)


def test_sources_and_new_output_must_be_ordinary(releases, tmp_path):
    root, doc, _ = releases
    linked = tmp_path / "link"
    linked.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        kit.prepare(linked)
    with pytest.raises(ValueError):
        kit.prepare(root, output=linked / "3")
    with pytest.raises(ValueError):
        kit.prepare(root, output=root / "3")
    existing = tmp_path / "already-empty"
    existing.mkdir()
    with pytest.raises(FileExistsError):
        kit.prepare(root, output=existing)
    assert not list(existing.iterdir())
    package = root / doc["extensions"][kit.URDF]["archive"]["filename"]
    package.rename(tmp_path / "archive")
    package.symlink_to(tmp_path / "archive")
    with pytest.raises(ValueError):
        kit.prepare(root)


def test_concurrent_empty_destination_is_preserved(releases, tmp_path, monkeypatch):
    root, _, _ = releases
    destination = tmp_path / "3"
    publish = kit.publish_new

    def race(staging, intended):
        intended.mkdir()
        publish(staging, intended)

    monkeypatch.setattr(kit, "publish_new", race)
    with pytest.raises(FileExistsError):
        kit.prepare(root, output=destination)
    assert not list(destination.iterdir())
    assert sorted(p.name for p in tmp_path.iterdir()) == ["3", "sources", "test.lock.json"]
