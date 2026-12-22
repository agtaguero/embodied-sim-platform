"""Offline upstream selection and Distribution streaming without external software."""

from argparse import Namespace
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.dev import image_promotion as flow, release_oci as oci, release_inventory as inventory
from scripts.dev.release_registry import INDEX, MANIFEST, Registry


ROLE = "postgres"
SOURCE = "docker.io/library/postgres"
PLATFORM = "linux/amd64"


def raw(obj):
    return json.dumps(obj, indent=1).encode() + b"\n"


@pytest.fixture
def bundle(tmp_path):
    archive = tmp_path / "release.oci.tar"
    index = tmp_path / "original.json"
    files = {"oci-layout": raw({"imageLayoutVersion": "1.0.0"})}

    def blob(data, media):
        key = oci.checksum(data)
        files["blobs/sha256/" + key[7:]] = data
        return {"mediaType": media, "digest": key, "size": len(data)}

    config = blob(raw({"os": "linux", "architecture": "amd64"}), "application/vnd.oci.image.config.v1+json")
    layer = blob(b"local" * 105000, "application/vnd.oci.image.layer.v1.tar+gzip")
    manifest = blob(raw({"schemaVersion": 2, "mediaType": MANIFEST[0], "config": config, "layers": [layer]}), MANIFEST[0])
    manifest["platform"] = {"os": "linux", "architecture": "amd64"}
    layout = {"mediaType": INDEX[0], "schemaVersion": 2, "manifests": [manifest]}
    files["index.json"] = raw(layout)
    other = dict(manifest, platform={"os": "linux", "architecture": "arm64"}, digest="sha256:" + "f" * 64)
    index.write_bytes(raw(dict(layout, manifests=[other, manifest])))

    def pack(*, extra=None, link=False):
        with tarfile.open(archive, "w") as stream:
            for name, content in [*files.items(), *([(extra, b"")] if extra else [])]:
                entry = tarfile.TarInfo(name)
                if link and name == extra:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "not-readable"
                entry.size = len(content)
                stream.addfile(entry, BytesIO(content))

    pack()
    catalog = {ROLE: {"upstream": SOURCE, "digest": oci.checksum(index.read_bytes())}}
    site = {"offlineUpstreamPlatforms": {ROLE: PLATFORM}, "candidate": {"pull": "private.invalid"},
            "candidateDirectory": str(tmp_path / "candidates")}
    receipt = oci.inspect(ROLE, catalog[ROLE], index, archive, PLATFORM)
    return SimpleNamespace(archive=archive, index=index, site=site, catalog=catalog, receipt=receipt,
                           files=files, manifest=manifest, config=config, layer=layer, pack=pack, tmp_path=tmp_path)


class Destination(Registry):
    """Use actual upload, copy, stat, and manifest readback paths with a private in-memory transport."""

    url = "https://candidate.invalid"
    upload_limit = None

    def __init__(self):
        self.manifests = {}
        self.blobs = {}
        self.chunks = []
        self.reads = []

    def manifest(self, repo, tag, missing=False):
        self.reads.append(tag)
        if missing and tag not in self.manifests:
            return None
        return self.manifests[tag]

    def request(self, method, path, data=None, content_type=None, missing=False):
        key = path.rsplit("/", 1)[1]
        assert path.startswith("/v2/sim-platform-build/postgres/")
        if method == "HEAD":
            if key not in self.blobs and missing:
                return 404, {}, b""
            return 200, {"Content-Length": str(len(self.blobs[key])), "Docker-Content-Digest": key}, b""
        if method == "POST":
            assert path.endswith("/blobs/uploads/")
            return 202, {"Location": path + "ticket"}, b""
        assert method == "PUT" and "/manifests/" in path and content_type == MANIFEST[0]
        digest = oci.checksum(data)
        self.manifests[key] = self.manifests[digest] = (digest, content_type, data)
        return 201, {}, b""

    @contextmanager
    def open(self, method, path, data, content_type, size):
        assert method == "PUT" and content_type == "application/octet-stream"
        checksum, = parse_qs(urlsplit(path).query)["digest"]
        parts = list(data)
        self.chunks.extend(map(len, parts))
        payload = b"".join(parts)
        assert oci.checksum(payload) == checksum and len(payload) == size
        self.blobs[checksum] = payload
        yield SimpleNamespace(status=201)


def test_platform_selection_stages_the_child_without_contacting_upstream(bundle, monkeypatch, capsys):
    b = bundle
    target = Destination()
    monkeypatch.setattr(flow, "client", lambda _: target)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("external process"))
    role, digest, recipe = flow.check_receipt(b.receipt, b.catalog)
    assert (role, digest, recipe) == (ROLE, b.manifest["digest"], None)
    assert b.receipt["upstream"] == SOURCE + "@" + b.catalog[ROLE]["digest"]
    assert digest != b.catalog[ROLE]["digest"]
    receipt_path = b.tmp_path / "receipt.json"
    inventory.write(receipt_path, b.receipt)
    args = Namespace(receipt=receipt_path, oci_archive=b.archive)
    flow.stage_record(b.site, args, b.catalog)
    assert capsys.readouterr().out.strip() == "private.invalid/sim-platform-build/postgres@" + digest
    evidence = Path(b.site["candidateDirectory"]) / ROLE / (digest[7:] + ".json")
    assert inventory.read(evidence)["receipt"] == b.receipt
    assert len(target.blobs) == 2 and max(target.chunks) == 256 * 1024 and digest in target.reads
    assert set(target.manifests) == {digest, flow.candidate_tag(b.receipt)}
    target.chunks.clear()
    flow.stage_record(b.site, args, b.catalog)
    assert not target.chunks


@pytest.mark.parametrize("fault", ["wrong-index", "platform", "digest", "site", "online", "fallback", "missing"])
def test_unapproved_or_wrong_source_never_reaches_the_writer(bundle, fault, monkeypatch):
    b = bundle
    monkeypatch.setattr(flow, "client", lambda *_: pytest.fail("invalid input reached the candidate registry"))
    if fault == "wrong-index":
        b.receipt["upstream_index"] += " "
    elif fault == "platform":
        b.receipt["platform"] = "linux/arm64"
    elif fault == "digest":
        b.receipt["manifest_digest"] = b.catalog[ROLE]["digest"]
    elif fault == "site":
        b.site["offlineUpstreamPlatforms"][ROLE] = "linux/arm64"
    elif fault == "online":
        b.site["upstreamPolicy"] = "/configured/policy"
    elif fault == "fallback":
        b.receipt = {"role": ROLE, "upstream": b.receipt["upstream"], "manifest_digest": b.catalog[ROLE]["digest"]}
        b.archive = None
    else:
        b.archive = None
    with pytest.raises(ValueError):
        flow.stage(b.site, b.receipt, b.catalog, oci_archive=b.archive)


@pytest.mark.parametrize("fault", ["duplicate", "link", "path", "missing", "wrong-config", "unrelated", "size", "layer"])
def test_rejects_incomplete_modified_or_ambiguous_tar_without_extraction(bundle, fault, monkeypatch):
    b = bundle
    layer = "blobs/sha256/" + b.layer["digest"][7:]
    extra = {"duplicate": "oci-layout", "link": "blobs/sha256/" + "4" * 64, "path": "../out"}.get(fault)
    if fault == "missing":
        del b.files[layer]
    elif fault == "wrong-config":
        path = "blobs/sha256/" + b.config["digest"][7:]
        b.files[path] = b.files[path].replace(b"amd64", b"arm64")
    elif fault == "unrelated":
        b.files["blobs/sha256/" + "4" * 64] = b"unused"
    elif fault == "size":
        b.files[layer] = b.files[layer][:-1]
    elif fault == "layer":
        b.files[layer] = b"x" + b.files[layer][1:]
    b.pack(extra=extra, link=fault == "link")
    with pytest.raises(ValueError):
        oci.inspect(ROLE, b.catalog[ROLE], b.index, b.archive, PLATFORM)
    if fault == "layer":
        target = Destination()
        monkeypatch.setattr(flow, "client", lambda _: target)
        with pytest.raises(ValueError, match="digest changed"):
            flow.stage(b.site, b.receipt, b.catalog, oci_archive=b.archive)
        assert not target.manifests


def test_command_requires_new_receipt_and_unique_platform(bundle, monkeypatch):
    b = bundle
    catalog = b.tmp_path / "catalog.json"
    receipt = b.tmp_path / "receipt.json"
    inventory.write(catalog, b.catalog)
    monkeypatch.setattr(inventory, "CATALOG", catalog)
    monkeypatch.setattr(sys, "argv", ["verify", "--role", ROLE, "--platform", PLATFORM, "--receipt", str(receipt),
                                      "--upstream-index", str(b.index), "--oci-archive", str(b.archive)])
    oci.main()
    assert inventory.read(receipt) == b.receipt
    with pytest.raises(SystemExit):
        oci.main()
    assert inventory.read(receipt) == b.receipt
    index = inventory.read(b.index)
    index["manifests"].append(b.manifest)
    b.index.write_bytes(raw(index))
    b.catalog[ROLE]["digest"] = oci.checksum(b.index.read_bytes())
    with pytest.raises(ValueError, match="exactly one"):
        oci.inspect(ROLE, b.catalog[ROLE], b.index, b.archive, PLATFORM)


def change_other_platform(b):
    index = inventory.read(b.index)
    index["manifests"][0]["digest"] = "sha256:" + "c" * 64
    b.index.write_bytes(raw(index))
    b.catalog[ROLE]["digest"] = oci.checksum(b.index.read_bytes())
    return oci.inspect(ROLE, b.catalog[ROLE], b.index, b.archive, PLATFORM)


def test_restage_rebinds_unchanged_child_to_new_index_after_success_only(bundle, monkeypatch):
    b = bundle
    target = Destination()
    monkeypatch.setattr(flow, "client", lambda _: target)
    receipt_file = b.tmp_path / "receipt.json"
    inventory.write(receipt_file, b.receipt)
    args = Namespace(receipt=receipt_file, oci_archive=b.archive)
    flow.stage_record(b.site, args, b.catalog)
    digest = b.receipt["manifest_digest"]
    evidence = Path(b.site["candidateDirectory"]) / ROLE / (digest[7:] + ".json")
    previous = dict(inventory.read(evidence), plannedRevision="r9")
    inventory.write(evidence, previous)
    updated = change_other_platform(b)
    assert updated["manifest_digest"] == digest and updated["upstream"] != b.receipt["upstream"]
    with pytest.raises(ValueError, match="offline upstream"):
        flow.check_receipt(b.receipt, b.catalog)
    inventory.write(receipt_file, updated)
    b.pack(extra="unexpected")
    with pytest.raises(ValueError):
        flow.stage_record(b.site, args, b.catalog)
    assert inventory.read(evidence) == previous
    b.pack()
    flow.stage_record(b.site, args, b.catalog)
    assert inventory.read(evidence) == dict(previous, receipt=updated)
    for other in ({"role": "other"}, {"platform": "linux/arm64"}, {"manifest_digest": "sha256:" + "8" * 64},
                  {"upstream": "different.invalid/repo@" + b.receipt["upstream"].split("@")[1]}):
        broken = dict(previous, receipt=dict(b.receipt, **other))
        inventory.write(evidence, broken)
        with pytest.raises(ValueError):
            flow.stage_record(b.site, args, b.catalog)
        assert inventory.read(evidence) == broken


def test_sweep_retains_older_index_without_blocking_unrelated_cleanup(bundle, monkeypatch, capsys):
    b = bundle
    target = Destination()
    formal = SimpleNamespace(url="https://formal.invalid", repositories=lambda: set())
    state = b.tmp_path / "state"
    state.mkdir()
    b.site.update(stateDirectory=str(state), candidateRetentionDays=1, consumers=[["kubectl"]],
                  formal={"url": formal.url, "pull": "formal.invalid"})
    b.site["candidate"]["url"] = target.url
    monkeypatch.setattr(flow, "client", lambda cfg: target if cfg["url"] == target.url else formal)
    rec = b.receipt
    sha = rec["manifest_digest"]
    inventory.write(state / "releases.json", inventory.advance(None, {
        "revision": "r2", "images": {ROLE: "sim-platform-build/" + ROLE + "@" + sha}
    }, "none", b.catalog))
    receipt_file = b.tmp_path / "receipt.json"
    inventory.write(receipt_file, rec)
    flow.stage_record(b.site, Namespace(receipt=receipt_file, oci_archive=b.archive), b.catalog)
    ledger = Path(b.site["candidateDirectory"]) / ROLE
    old = ledger / (sha[7:] + ".json")
    proof = flow.proof_path(state, ROLE, sha)
    proof.parent.mkdir(parents=True)
    inventory.write(proof, {"before": "index change"})
    updated = change_other_platform(b)
    # A second, expired candidate has no remaining registry objects.
    current = b.catalog[ROLE]["digest"]
    obsolete = ledger / (current[7:] + ".json")
    inventory.write(obsolete, {"staged": 1, "receipt": {
        "role": ROLE, "upstream": updated["upstream"], "manifest_digest": current,
    }})
    live = ["sim-platform-build/" + ROLE + "@" + sha]
    monkeypatch.setattr(flow, "collect", lambda *args: live)
    monkeypatch.setattr(flow, "live_readback", lambda *args: {})
    monkeypatch.setattr(flow, "frozen_task_holds", lambda *args: set())
    monkeypatch.setattr(inventory, "retire_versions", lambda *args: None)
    monkeypatch.setattr(target, "repositories", lambda: set())
    monkeypatch.setattr(target, "tags", lambda repo: [])
    monkeypatch.setattr(target, "closure", lambda repo, digest: {digest})
    protected = []
    def sync(*args, candidate_holds, **kwargs):
        protected.append(candidate_holds)
        return set()
    monkeypatch.setattr(flow, "sync_host", sync)
    args = Namespace(command="sweep", completed_build=[], in_use=None)
    flow.operate(args, b.catalog, b.site)
    assert not obsolete.exists() and protected[-1] == {sha}
    live.clear()
    flow.operate(args, b.catalog, b.site)
    assert old.is_file() and proof.is_file() and protected[-1] == {sha}
    assert "previous upstream index" in capsys.readouterr().out
    with pytest.raises(ValueError):
        flow.operate(Namespace(command="discard", completed_build=[receipt_file], in_use=None), b.catalog, b.site)
    assert old.is_file()
    inventory.write(receipt_file, updated)
    flow.stage_record(b.site, Namespace(receipt=receipt_file, oci_archive=b.archive), b.catalog)
    assert inventory.read(proof) == {"before": "index change"}
    target.manifests.clear()
    flow.operate(args, b.catalog, b.site)
    assert not old.exists() and not proof.exists() and not protected[-1]
