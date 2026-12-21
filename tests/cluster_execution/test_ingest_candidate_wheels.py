"""Prove offline candidate intake, including reuse after a real catalog append, with inert test wheels."""

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import stat
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import pytest

from scripts.dev import ingest_candidate_wheels as intake


ROLE = "bench-robocasa"
SOURCE = "https://files.pythonhosted.org/packages/aa/bb/" + "c" * 60 + "/"


def test_only_preverified_kit_cache_accepts_its_exact_expanded_size():
    size, expanded = intake.KIT_BYTES
    member = ZipInfo("kit/locked-resource.bin")
    member.file_size = expanded
    archive = SimpleNamespace(infolist=lambda: [member])
    assert intake.contents(archive, size, verified_pin=intake.KIT_CACHE) == ({member.filename: member}, expanded)
    for pin in (None, "c" * 64):
        with pytest.raises(ValueError, match="oversized"):
            intake.contents(archive, size, verified_pin=pin)
    with pytest.raises(ValueError, match="length"):
        intake.contents(archive, size - 1, verified_pin=intake.KIT_CACHE)
    for change in (-1, 1):
        member.file_size = expanded + change
        with pytest.raises(ValueError, match="size"):
            intake.contents(archive, size, verified_pin=intake.KIT_CACHE)


def make_wheel(package, fault=None):
    folder = package + "-1.dist-info/"
    record = folder + "RECORD"
    label = "wrong" if fault == "name" else package
    tag = "py2-none-any" if fault == "target" else "py3-none-any"
    label_bytes = f"Wheel-Version: 1.0\nTag: {tag}\n".encode()
    if fault in {"native", "pure", "abi", "ambiguous"}:
        label_bytes = b"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: cp310-cp310-linux_x86_64\n"
        if fault == "pure":
            label_bytes = label_bytes.replace(b"false", b"true")
        if fault == "abi":
            label_bytes = label_bytes.replace(b"cp310-cp310", b"cp310-cp311")
        if fault == "ambiguous":
            label_bytes += b"Tag: cp310-cp311-linux_x86_64\n"
    if fault in {"skbuild", "invalid-skbuild", "extra-prose"}:
        label_bytes = b"Wheel-Version: 1.0\r\nGenerator: skbuild 0.17.6\r\n\r\nTag: py3-none-any\r\n"
        if fault == "invalid-skbuild":
            label_bytes = label_bytes.replace(b"py3", b"py2")
        if fault == "extra-prose":
            label_bytes += b"more tags\n"
    body = {
        package + "/__init__.py": b"raise AssertionError('never import')",
        folder + "METADATA": f"Metadata-Version: 2.1\nName: {label}\nVersion: 1\n".encode(),
        folder + "WHEEL": label_bytes,
    }
    if fault in {"../escape", "/absolute", "dir//file", "one\\two", "x/./f", "other.dist-info/extra"}:
        body[fault] = b"file"
    if fault == "parent-file":
        body[package] = b"file"
    rows = []
    output = BytesIO()
    with ZipFile(output, "w") as wheel:
        for name, data in body.items():
            entry = ZipInfo(name)
            if fault == "link" and not rows:
                entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            hashed = base64.urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
            if fault in {"hex", "hex-invalid", "mixed"} and not (fault == "mixed" and rows):
                hashed = "a" * 64 if fault == "hex-invalid" else sha256(data).hexdigest()
            rows.append(f"{name},sha256={hashed},{len(data)}")
            wheel.writestr(entry, data)
        if fault == "gap":
            rows.pop(0)
        if fault == "duplicate":
            rows.append(rows[0])
        if fault == "digest":
            rows[0] = rows[0].replace("sha256=", "sha256=x")
        if fault == "length":
            rows[0] = rows[0].rsplit(",", 1)[0] + ",0"
        if fault != "missing-self":
            rows.append(record + (",sha256=x,1" if fault == "self" else ",,"))
        wheel.writestr(record, "\n".join(rows))
    return output.getvalue()


def save(path, obj):
    path.write_text(json.dumps(obj))
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    stage = tmp_path / "incoming"
    stage.mkdir(mode=0o700)
    library = tmp_path / "library"
    base = library / "manifests/base/catalog.json"
    base.parent.mkdir(parents=True)
    parent = {"schema": "sim-local.materials-catalog.v1", "batch": "base", "items": {}, "objects": {}}
    base_sha = save(base, parent)
    inventory = tmp_path / "release.json"
    plan = tmp_path / "plan.json"
    csv = tmp_path / "pinned.csv"
    commit = "1" * 40
    monkeypatch.setattr(intake.plans.updates, "revision", lambda root, revision: commit)

    def prepare(fault=None):
        listings, needs, rows = [], {}, []
        for package in ("first", "second"):
            native = package == "second" and fault in {"native", "pure", "abi", "ambiguous"}
            tags = "cp310-cp310-manylinux1_x86_64" if native else "py3-none-any"
            file = stage / (package + "-1-" + tags + ".whl")
            data = make_wheel(package, fault if package == "second" else None)
            file.write_bytes(data)
            pin = sha256(data).hexdigest()
            row = dict(filename=file.name, sha256=pin, url=SOURCE + file.name, bytes=len(data))
            listings.append(dict(row, indexed_size=True, index_sha256="2" * 64, yanked=False, requires_python=None))
            needs[pin] = {ROLE: (package, "1", "3.10", {})}
            rows.append(row)
        digest = save(inventory, {"schema": "sim-platform-release-inventory.v1", "files": listings})
        csv.write_text("filename,sha256,bytes,url,roles\n" + "".join(
            f"{r['filename']},{r['sha256']},{r['bytes']},{r['url']},{ROLE}\n" for r in rows))
        approval = sha256(csv.read_bytes()).hexdigest()
        for row in rows:
            save(stage / (row["filename"] + ".json"), dict(row, source_csv_sha256=approval, http=200, redirects=0))
        monkeypatch.setattr(intake.plans, "collect", lambda *args: (needs, {ROLE: []}))
        resolved = intake.plans.resolve(intake.MaterialCatalog(base, base_sha, None),
                                        commit, [ROLE], inventory, digest, None)
        cli = ["--plan", str(plan), save(plan, resolved), "--approval", str(csv), approval,
               "--material-catalog", str(base), "--release-inventory", str(inventory), "--stage", str(stage)]
        return SimpleNamespace(rows=rows, cli=cli, library=library, plan=plan, stage=stage, base=base,
                               append=["--append-bytes", str(sum(row["bytes"] for row in rows)),
                                       "--min-free-bytes", "1"])

    return prepare


def extension(args, result):
    path = args.library / "manifests" / result["batch"] / "catalog.json"
    assert sha256(path.read_bytes()).hexdigest() == result["catalog_sha256"]
    return ["--extension", str(path), result["catalog_sha256"]]


def test_read_only_by_default_then_append_and_reuse_without_rewriting(setup, capsys):
    args = setup()
    original = args.base.read_bytes()
    assert intake.main(args.cli) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["extension"] is None and preview["reused"] == 0 and not (args.library / "blobs").exists()
    assert [v["payloads"] for v in preview["verified"].values()] == [3, 3]
    assert intake.main(args.cli + args.append) == 0
    report = json.loads(capsys.readouterr().out)
    batch = report["extension"]
    assert batch["inputs"] == 2 and batch["new_blob_bytes"] == preview["append_bytes"]
    assert report["roles"] == [ROLE] and not report["installed"] and not report["built"]
    assert args.base.read_bytes() == original
    path = Path(extension(args, batch)[1])
    before = path.stat()
    assert intake.main(args.cli + args.append) == 0
    repeated = json.loads(capsys.readouterr().out)["extension"]
    assert repeated["catalog_sha256"] == batch["catalog_sha256"] and not repeated["new_blob_bytes"]
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert intake.main(args.cli + extension(args, batch) + ["--append-bytes", "0", "--min-free-bytes", "1"]) == 0
    reused = json.loads(capsys.readouterr().out)
    assert reused["reused"] == 2 and reused["extension"] is None and reused["append_bytes"] == 0
    assert len(list((args.library / "manifests").iterdir())) == 2


def test_incomplete_transfer_has_an_explicit_read_only_result(setup, capsys):
    args = setup()
    name = args.rows[-1]["filename"]
    for suffix in ("", ".json"):
        (args.stage / (name + suffix)).unlink()
    assert intake.main(args.cli) == 1
    report = json.loads(capsys.readouterr().out)
    assert len(report["verified"]) == 1 and report["missing"] == 1
    assert report["pending_bytes"] == args.rows[-1]["bytes"]
    with pytest.raises(SystemExit):
        intake.main(args.cli + args.append)
    assert not (args.library / "blobs").exists()


@pytest.mark.parametrize("fault", ["../escape", "/absolute", "dir//file", "one\\two", "x/./f", "link",
                                   "other.dist-info/extra", "digest", "length", "gap", "duplicate",
                                   "name", "target", "self", "missing-self", "parent-file"])
def test_invalid_second_archive_keeps_the_first_private_even_if_pinned(setup, fault):
    args = setup(fault)
    with pytest.raises(SystemExit) as caught:
        intake.main(args.cli + args.append)
    assert caught.value.code == 2
    assert not (args.library / "blobs").exists()
    assert list((args.library / "manifests").iterdir()) == [args.base.parent]


@pytest.mark.parametrize("fault", ["byte-count", "no-reserve", "capacity", "plan", "inventory", "parent",
                                   "receipt", "stopped", "outer-hash", "role", "directory"])
def test_invalid_inputs_are_rejected_before_publishing(setup, fault):
    args = setup()
    target = args.stage / args.rows[-1]["filename"]
    if fault == "byte-count":
        args.append[1] = "1"
    elif fault == "no-reserve":
        args.append = args.append[:2]
    elif fault == "capacity":
        args.append[-1] = str(2**70)
    elif fault in {"role", "plan"}:
        plan = json.loads(args.plan.read_bytes())
        if fault == "role":
            plan["roles"] = {"other": {}}
        else:
            plan["source_commit"] = "2" * 40
        args.cli[2] = save(args.plan, plan)
    elif fault == "inventory":
        Path(args.cli[args.cli.index("--release-inventory") + 1]).write_bytes(b"{}")
    elif fault == "parent":
        args.base.write_bytes(b"{}")
    elif fault == "receipt":
        Path(str(target) + ".json").write_bytes(b"{}")
    elif fault == "stopped":
        (args.stage / "stopped.json").touch()
    elif fault == "outer-hash":
        target.write_bytes(b"x" * target.stat().st_size)
    elif fault == "directory":
        source = args.stage.with_name("reference")
        source.symlink_to(args.stage)
        args.cli[-1] = str(source)
    with pytest.raises(SystemExit) as caught:
        intake.main(args.cli + args.append)
    assert caught.value.code == 2
    assert not (args.library / "blobs").exists()


def test_stale_extension_cannot_hide_missing_or_corrupt_blobs(setup, capsys):
    args = setup()
    assert intake.main(args.cli + args.append) == 0
    batch = json.loads(capsys.readouterr().out)["extension"]
    extra = extension(args, batch)
    digest = args.rows[0]["sha256"]
    blob = args.library / "blobs/sha256" / digest[:2] / digest
    blob.unlink()
    blob.write_bytes(b"x" * args.rows[0]["bytes"])
    with pytest.raises(SystemExit):
        intake.main(args.cli + extra)
    assert blob.read_bytes() == b"x" * args.rows[0]["bytes"]


@pytest.mark.parametrize("fault", ["blob", "catalog", "missing-receipt", "receipt", "receipt-link",
                                   "unpaired", "stopped", "staged-damage", "hash-conflict", "orphan"])
def test_catalog_cannot_hide_changed_or_unpaired_inputs(setup, capsys, tmp_path, monkeypatch, fault):
    args = setup()
    assert intake.main(args.cli + args.append) == 0
    batch = json.loads(capsys.readouterr().out)["extension"]
    extra = extension(args, batch)
    first = args.rows[0]
    name, pin = first["filename"], first["sha256"]
    file = args.stage / name
    control = file.with_name(name + ".json")
    file.unlink()
    latest = Path(extra[1])
    if fault == "blob":
        obj = args.library / "blobs/sha256" / pin[:2] / pin
        obj.unlink()
        obj.write_bytes(b"x" * first["bytes"])
    elif fault == "catalog":
        extra[-1] = "9" * 64
    elif fault == "missing-receipt":
        control.unlink()
    elif fault == "receipt":
        data = json.loads(control.read_bytes())
        data["source_csv_sha256"] = "e" * 64
        save(control, data)
    elif fault == "receipt-link":
        alternate = tmp_path / "control"
        control.rename(alternate)
        control.symlink_to(alternate)
    elif fault == "unpaired":
        # A real staged copy must take precedence, including its own transfer receipt.
        (args.stage / (args.rows[1]["filename"] + ".json")).unlink()
    elif fault == "stopped":
        (args.stage / "stopped.json").write_text("{}")
    elif fault == "staged-damage":
        file.write_bytes(b"x" * first["bytes"])
    elif fault == "hash-conflict":
        manifest = json.loads(latest.read_bytes())
        item = next(e for e in manifest["items"].values() if e["filename"] == name)
        item["expected_sha256"] = item["blob_sha256"] = args.rows[1]["sha256"]
        different = latest.parents[1] / "other" / "catalog.json"
        different.parent.mkdir()
        manifest["batch"] = different.parent.name
        extra = ["--extension", str(different), save(different, manifest)]
    else:
        (args.stage / "unknown").touch()
    monkeypatch.setattr(intake.fetch, "build_opener", lambda *_: pytest.fail("Unexpected network request"))
    with pytest.raises(SystemExit) as exc:
        intake.fetch.main(args.cli[:6] + args.cli[-2:] + ["--reuse-catalog", *extra[1:], "--fetch-bytes", "0"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        intake.main(args.cli + extra + ["--reuse-archived", "--append-bytes", "0", "--min-free-bytes", "1"])
    assert exc.value.code == 2


def test_resume_from_receipts_after_staging_bytes_are_gone(setup, capsys):
    args = setup()
    assert intake.main(args.cli + args.append) == 0
    extra = extension(args, json.loads(capsys.readouterr().out)["extension"])
    for row in args.rows:
        (args.stage / row["filename"]).unlink()
    before = {p: p.read_bytes() for p in args.stage.iterdir()}
    with pytest.raises(SystemExit):
        intake.main(args.cli + extra)
    command = args.cli[:6] + args.cli[-2:]
    with pytest.raises(SystemExit):
        intake.fetch.main(command)
    intake.fetch.main(command + ["--reuse-catalog", *extra[1:]])
    summary = json.loads(capsys.readouterr().out)
    assert summary["from_catalog"] == summary["existing"] == 2
    assert summary["pending_before_bytes"] == summary["fetched"] == 0
    assert summary["catalog_sha256"] == extra[-1]
    assert intake.main(args.cli + extra + ["--reuse-archived", "--append-bytes", "0", "--min-free-bytes", "1"]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["from_catalog"] == verified["reused"] == len(verified["verified"]) == 2
    assert verified["extension"] is None and verified["pending_bytes"] == 0
    assert before == {p: p.read_bytes() for p in args.stage.iterdir()}


@pytest.mark.parametrize("receipts_only", [False, True])
def test_appending_only_the_outstanding_file_to_a_pinned_partial_batch(setup, capsys, tmp_path, monkeypatch,
                                                                       receipts_only):
    args = setup()
    first, second = args.rows
    stage = tmp_path / "earlier"
    stage.mkdir(mode=0o700)
    csv = tmp_path / "subset.csv"
    csv.write_text("".join(Path(args.cli[4]).read_text().splitlines(keepends=True)[:2]))
    approval = sha256(csv.read_bytes()).hexdigest()
    name = first["filename"]
    (stage / name).write_bytes((args.stage / name).read_bytes())
    save(stage / (name + ".json"), dict(first, source_csv_sha256=approval, http=200, redirects=0))
    subset = [*args.cli[:4], str(csv), approval, *args.cli[6:-1], str(stage)]
    assert intake.main(subset + ["--append-bytes", str(first["bytes"]), "--min-free-bytes", "1"]) == 0
    partial = json.loads(capsys.readouterr().out)["extension"]
    extra = extension(args, partial)
    path = Path(extra[1])
    previous = json.loads(path.read_bytes())
    if receipts_only:
        from email.message import Message

        (args.stage / name).unlink()
        next_bytes = (args.stage / second["filename"]).read_bytes()
        for suffix in ("", ".json"):
            (args.stage / (second["filename"] + suffix)).unlink()
        calls = []

        def request(req, timeout):
            calls.append(req.full_url)
            response = BytesIO(next_bytes)
            response.status = 200
            response.geturl = lambda: second["url"]
            response.headers = Message()
            response.headers["Content-Length"] = str(len(next_bytes))
            return response

        monkeypatch.setattr(intake.fetch, "build_opener", lambda *_: SimpleNamespace(open=request))
        download = args.cli[:6] + args.cli[-2:] + ["--reuse-catalog", *extra[1:]]
        with pytest.raises(SystemExit):
            intake.fetch.main(download + ["--fetch-bytes", str(first["bytes"] + second["bytes"])])
        assert not calls
        extra += ["--reuse-archived"]
        assert intake.main(args.cli + extra) == 1
        preview = json.loads(capsys.readouterr().out)
        assert preview["pending_bytes"] == len(next_bytes) and preview["from_catalog"] == 1
        intake.fetch.main(download + ["--fetch-bytes", str(len(next_bytes))])
        fetched = json.loads(capsys.readouterr().out)
        assert calls == [second["url"]] and fetched["fetched"] == fetched["from_catalog"] == 1
        assert not (args.stage / name).exists()
    with pytest.raises(SystemExit):
        intake.main(args.cli + extra + args.append)
    assert intake.main(args.cli + extra + ["--append-bytes", str(second["bytes"]), "--min-free-bytes", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    final = report["extension"]
    assert final["inputs"] == report["reused"] == 1 and final["new_blob_bytes"] == second["bytes"]
    assert final["parent_sha256"] == partial["catalog_sha256"]
    catalog = json.loads(Path(extension(args, final)[1]).read_bytes())
    assert catalog["intake"] == [second["sha256"]] and len(catalog["objects"]) == 2
    for key, original in previous["items"].items():
        assert catalog["items"][key] == original
    assert path.read_bytes() == intake.materials.encode(previous)


def test_changed_second_input_during_append_leaves_no_partial_catalog(setup, monkeypatch):
    args = setup()
    original = intake.materials.stage

    def mutate(path, *rest):
        if path.name == args.rows[1]["filename"]:
            path.write_bytes(b"x" * path.stat().st_size)
        return original(path, *rest)

    monkeypatch.setattr(intake.materials, "stage", mutate)
    with pytest.raises(SystemExit):
        intake.main(args.cli + args.append)
    assert not (args.library / "blobs").exists()
    assert list((args.library / "manifests").iterdir()) == [args.base.parent]
    assert not list(args.library.glob(".incoming-*"))


@pytest.mark.parametrize("fault,option", [("native", "--native-linux-sha256"), ("hex", "--hex-record-sha256")])
def test_reviewed_legacy_wheel_preserves_bytes_and_reuse(setup, capsys, fault, option):
    args = setup(fault)
    row = args.rows[-1]
    file = args.stage / row["filename"]
    original = file.read_bytes()
    pin = row["sha256"]
    for flags in ([], [option, "0" * 64], [option, pin, option, pin]):
        with pytest.raises(SystemExit):
            intake.main(args.cli + flags + args.append)
        assert not (args.library / "blobs").exists()
    flags = [option, pin]
    assert intake.main(args.cli + flags + args.append) == 0
    report = json.loads(capsys.readouterr().out)
    receipt = report["verified"][pin]
    if fault == "native":
        assert receipt["original_filename"] == file.name
        assert receipt["catalog_filename"] == "second-1-cp310-cp310-linux_x86_64.whl"
    else:
        assert receipt["record_encoding"] == "hex-sha256"
    assert file.read_bytes() == (args.library / "blobs" / "sha256" / pin[:2] / pin).read_bytes() == original
    file.unlink()
    chain = extension(args, report["extension"])
    assert intake.main(args.cli + flags + chain + ["--reuse-archived"]) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["verified"] == report["verified"]
    assert replay["from_catalog"] == 1 and replay["reused"] == 2


@pytest.mark.parametrize("fault", ["pure", "abi", "ambiguous", "hex-invalid", "mixed"])
def test_review_cannot_override_identity_or_digest(setup, fault):
    args = setup(fault)
    option = "--hex-record-sha256" if fault in {"hex-invalid", "mixed"} else "--native-linux-sha256"
    with pytest.raises(SystemExit):
        intake.main(args.cli + [option, args.rows[-1]["sha256"]] + args.append)
    assert not (args.library / "blobs").exists()


@pytest.mark.parametrize("fault", ["skbuild", "invalid-skbuild", "extra-prose"])
def test_skbuild_tag_trailer_only_accepts_complete_tags(setup, fault):
    args = setup(fault)
    if fault == "skbuild":
        assert intake.main(args.cli) == 0
    else:
        with pytest.raises(SystemExit):
            intake.main(args.cli)
