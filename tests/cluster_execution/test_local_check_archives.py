"""Archive readback is evidence for recovery. It cannot release a hold or run an image."""

from hashlib import sha256
import io
import json
import shutil
import subprocess
import tarfile

import pytest

from scripts.dev import review_local_image_retention as audit
from tests.cluster_execution import test_local_check_receipts as paired, test_local_image_retention as local

records = paired.records


def export(tmp_path, records, fault=None):
    _, coverage, rows, pins = records
    files = {}
    media = "application/vnd.oci.image."
    tags = [rows[key]["local_tag"] for key in ("cold", "warm")]

    def blob(data, kind):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        key = sha256(raw).hexdigest()
        files["blobs/sha256/" + key] = raw
        return dict(size=len(raw), digest="sha256:" + key, mediaType=media + kind)

    layers = [blob(b"layer-1", "layer.v1.tar"), blob(b"layer-2", "layer.v1.tar")]
    diff_ids = [r["digest"] for r in layers]
    config = dict(os="linux", architecture="amd64",
                  config={"User": "1000:1000", "Labels": {"org.opencontainers.image.revision": local.COMMIT}},
                  rootfs=dict(type="layers", diff_ids=diff_ids))
    if fault == "user":
        config["config"]["User"] = "0:0"
    if fault == "order":
        diff_ids.reverse()
    conf = blob(config, "config.v1+json")
    for mode in ("cold", "warm"):
        rows[mode]["local_id"] = conf["digest"]
        if fault == "legacy":
            rows[mode].update(schema="sim-platform-image-receipt.v1", manifest_digest=conf["digest"])
    state, _ = local.reports({r["local_tag"]: r["local_id"] for r in rows.values()})
    coverage["docker"] = local.store.coverage(coverage["images"], state["objects"])
    if fault == "tag":
        tags[1] = rows["build"]["local_tag"]
    if fault == "partial":
        tags.pop()
    manifest = blob(dict(schemaVersion=2, mediaType=media + "manifest.v1+json",
                         config=conf, layers=layers), "manifest.v1+json")
    descriptors = [dict(manifest, annotations={"io.containerd.image.name": "docker.io/" + tag,
                                               "org.opencontainers.image.ref.name": tag.split(":")[1]}) for tag in tags]
    if fault == "index":
        descriptors.pop()
    if fault == "size":
        descriptors[0]["size"] += 1
    files["index.json"] = json.dumps(dict(schemaVersion=2, mediaType=media + "index.v1+json",
                                          manifests=descriptors)).encode()
    files["oci-layout"] = b'{"imageLayoutVersion":"1.0.0"}'
    entries = [dict(Config="blobs/sha256/" + conf["digest"][7:], RepoTags=tags,
                    Layers=["blobs/sha256/" + layer["digest"][7:] for layer in layers])]
    files["manifest.json"] = json.dumps(entries).encode()
    if fault == "blob":
        files[entries[0]["Layers"][0]] = b"corrupt"
    if fault == "keys":
        files["manifest.json"] = files["manifest.json"].replace(b'"Layers":', b'"Layers": [], "Layers":')
    archive = tmp_path / "checks.tar"
    with tarfile.open(archive, mode="w") as handle:
        for name, raw in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            if name == entries[0]["Layers"][0]:
                if fault == "size-pax":
                    info.pax_headers = {"size": str(len(raw))}
                if fault == "redirect":
                    info.pax_headers = {"path": "../not-a-blob"}
            handle.addfile(info, io.BytesIO(raw))
        if fault in {"repeat", "escape", "link"}:
            info = tarfile.TarInfo("../aux" if fault == "escape" else "index.json" if fault == "repeat" else "linked")
            if fault == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = "index.json"
            handle.addfile(info)
    if fault == "appended":
        with archive.open("ab") as handle:
            handle.write(b"unexpected")
    if fault == "header":
        archive.write_bytes(archive.read_bytes()[:300])
    if fault == "zstd":
        packed = tmp_path / "checks.tar.zst"
        packed.write_bytes(subprocess.check_output(["zstd", "-qc", str(archive)]))
        archive = packed
    pin = sha256(archive.read_bytes()).hexdigest()
    if fault == "pin":
        pin = "e" * 64
    spec = (str(archive), pin, "100" if fault == "limit" else "1048576")
    return state, coverage, pins(), spec


@pytest.mark.parametrize("kind", [None, "legacy", "zstd", "size-pax"])
def test_archive_proves_contents_without_granting_deletion(records, tmp_path, capsys, kind):
    if kind == "zstd" and not shutil.which("zstd"):
        pytest.skip("Requires the optional local zstd reader")
    state, coverage, pins, spec = export(tmp_path, records, kind)
    args = ["--inventory", *local.write(tmp_path / "inventory", state),
            "--coverage", *local.write(tmp_path / "coverage", coverage), "--check-archive", *spec]
    for pin in pins:
        args.extend(["--pair-receipt", *pin])
    assert audit.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    trial = result["check_archives"]
    assert trial["configs"] == 1 and trial["tags"] == 2 and trial["missing_tags"] == []
    assert not result["deletion_authorized"] and not result["external_references_checked"]
    assert not trial["restore_tested"] and not trial["loaded"]
    assert trial["archives"][0]["sha256"] == spec[1]
    assert result["simulation"]["check_tags"] == (0 if kind == "legacy" else 2)


@pytest.mark.parametrize("fault", ["user", "order", "tag", "partial", "index", "size", "blob", "keys", "repeat",
                                   "escape", "link", "header", "appended", "limit", "pin", "missing", "duplicate", "redirect"])
def test_archive_rejects_drift_and_unverifiable_pairs(records, tmp_path, fault):
    state, coverage, pins, spec = export(tmp_path, records, fault)
    archives = [spec] * (2 if fault == "duplicate" else 1)
    with pytest.raises(ValueError):
        audit.review(state, coverage, receipts=[] if fault == "missing" else pins, archives=archives)


def test_verified_archive_does_not_clear_rollback_hold(records, tmp_path):
    state, coverage, pins, spec = export(tmp_path, records)
    check = records[2]["warm"]
    held = audit.review(state, coverage, receipts=pins, keep=[check["local_tag"]], archives=[spec])
    assert held["check_archives"]["configs"] == 1
    assert held["holds"][check["local_id"]] == ["explicit-keep"]
    assert held["simulation"]["check_tags"] == 0


def test_reader_rejects_an_alias_and_changed_snapshot(records, tmp_path, monkeypatch):
    state, coverage, pins, spec = export(tmp_path, records)
    alias = tmp_path / "alias"
    alias.symlink_to(spec[0])
    with pytest.raises(ValueError, match="without symlinks"):
        audit.review(state, coverage, receipts=pins, archives=[(str(alias), *spec[1:])])
    reader = audit.local_check_archive
    expected = reader._stamp
    calls = []

    def changing(path):
        calls.append(path)
        return (*expected(path), len(calls))

    monkeypatch.setattr(reader, "_stamp", changing)
    with pytest.raises(ValueError, match="changed"):
        audit.review(state, coverage, receipts=pins, archives=[spec])
