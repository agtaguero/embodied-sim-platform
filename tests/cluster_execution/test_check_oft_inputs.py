"""OFT preflight checks bytes and source ownership without running any candidate code."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.dev import check_oft_inputs as oft


def read(path):
    return (oft.build.ROOT / path).read_bytes()


def materials(tmp_path):
    spec = json.loads(read(oft.SPEC))
    runtime, = spec["runtimes"]
    checkout = [oft.build.native_source_record(s, read)[0] for s in spec["sources"]]
    pins = {(item["destination"], item["commit"]): ("f" * 64, "tree") for item in checkout}
    filename = "tokenizers-0.19.1-cp310-cp310-manylinux2014_x86_64.whl"
    body = dict(present={"tokenizers": filename}, present_payloads_checked=True, packages=1, wheel_pins=1,
                role=oft.ROLE, target="linux/amd64", python="3.10", wheel_lock_sha256=runtime["lock_sha256"],
                missing_sha256={}, unresolved={}, source_products_unlocked=[], base_dependency_conflicts=[],
                extra_dependency_conflicts=[], unverified_extras={},
                unverified_editables={"transformers": {"version": "4.40.1", "directory": "oft-transformers-source",
                                                      "revision": checkout[1]["commit"]}})
    blob = tmp_path / "pack"
    blob.write_bytes(b"pack")
    staged = dict(sources=checkout, runtimes=[dict(staged_wheels={filename: "c" * 64})])
    store = SimpleNamespace(checksum="a" * 64, wheels={filename: "c" * 64}, scratch=tmp_path, packs=pins,
                            blob=lambda _: blob, receipt=lambda: {"sources": [
                                dict(checkout=k, commit=rev, origin="git-pack") for k, rev in sorted(pins)]})
    return store, body, staged


@pytest.mark.parametrize("field,value", [
    ("missing_sha256", {"abc": "hash"}), ("wheel_pins", 2), ("present_payloads_checked", False),
    ("unresolved", {"item": "raw"}), ("source_products_unlocked", ["pkg"]), ("python", "3.11"),
    ("base_dependency_conflicts", [["issue"]]), ("extra_dependency_conflicts", None),
    ("unverified_extras", {"unknown": ["extra"]}), ("unverified_editables", {}),
])
def test_no_partial_wheel_review_reaches_staging(tmp_path, monkeypatch, field, value):
    store, body, _ = materials(tmp_path)
    body[field] = value
    monkeypatch.setattr(oft.wheels, "check", lambda *_, **kw: body)
    with pytest.raises(ValueError, match="OFT wheel"):
        oft.review(store, read, "a" * 40, 1024, ("inputs", "pin"), 2048)


@pytest.mark.parametrize("fault", ["", "no-source", "commit", "other-source", "wrong-pack", "wheel", "disk"])
def test_review_uses_only_sealed_sources_and_cross_checks_the_staged_bytes(tmp_path, monkeypatch, fault):
    store, body, staged = materials(tmp_path)
    base = tmp_path / "context"
    spec = json.loads(read(oft.SPEC))
    pins = list(store.packs)
    if fault == "no-source":
        del store.packs[pins[0]]
    elif fault == "commit":
        staged["sources"][1]["commit"] = "0" * 40
    elif fault == "other-source":
        store.receipt = lambda: {"sources": [dict(checkout=k, commit=r, origin="directory") for k, r in pins]}
    elif fault == "wrong-pack":
        body["unverified_editables"]["transformers"]["revision"] = "0" * 40
    elif fault == "wheel":
        staged["runtimes"][0]["staged_wheels"] = {"unexpected": "c" * 64}
    elif fault == "disk":
        monkeypatch.setattr(oft.shutil, "disk_usage", lambda _: SimpleNamespace(free=1023))

    def inspect(actual, role, *, read, verify):
        assert actual is store and role == oft.ROLE and verify
        assert read(oft.build.ROOT / oft.SPEC) == (oft.build.ROOT / oft.SPEC).read_bytes()
        return deepcopy(body)

    def native(path, context, *, offline, store, min_free_bytes):
        assert path == base / oft.SPEC and context == base and offline and min_free_bytes == 1024
        assert store.scratch == tmp_path
        return spec["base_image"], staged

    monkeypatch.setattr(oft.wheels, "check", inspect)
    monkeypatch.setattr(oft.shared, "archive_bases", lambda *_: {"checked": True})
    monkeypatch.setattr(oft.shared, "prepare_platform", lambda *_, **kw: (base, {"runtime": {}}))
    monkeypatch.setattr(oft.build, "native_materials", native)
    monkeypatch.setattr(oft.build, "debian_packages", lambda *_, **kw: {"pinned": "yes"})
    if fault:
        with pytest.raises(ValueError):
            oft.review(store, read, "a" * 40, 1024, ("inputs", "pin"), 2048)
        return
    result = oft.review(store, read, "a" * 40, 1024, ("inputs", "pin"), 2048)
    assert result["source_commit"] == "a" * 40 and result["role"] == oft.ROLE
    assert result["proposal_sha256"] == sha256(read(oft.SPEC)).hexdigest()
    assert result["source_checkouts_checked"] and not result["built"] and not result["enrolled"]
    assert not result["editable_installation_checked"] and result["base_inputs_sha256"] == "pin"
    assert result["materials"]["sources"] == store.receipt()["sources"]


@pytest.mark.parametrize("change", ["abi", "interpreter", "imports", "base", "system", "lock"])
def test_context_requires_the_two_distinct_bases_and_exact_runtime(change):
    spec = json.loads(read(oft.SPEC))
    runtime, = spec["runtimes"]
    if change == "abi":
        runtime["version"] = "3.11"
    elif change == "interpreter":
        runtime["python"] = "/usr/bin/python3"
    elif change == "imports":
        runtime["imports"].remove("tensorflow")
    elif change == "base":
        spec["runtime_python_image"] = spec["base_image"]
    elif change == "system":
        spec["system_packages"]["lock_sha256"] = "0" * 64
    else:
        runtime["lock_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        oft.recipe(lambda p: json.dumps(spec).encode() if p == oft.SPEC else read(p))


def test_review_command_does_not_persist_an_unpacked_directory(tmp_path, monkeypatch, capsys):
    scratch = []

    def fake_review(store, read, commit, reserve, receipt, limit):
        scratch.append(store.scratch)
        assert store.scratch.is_dir() and reserve == 10 and limit == 123
        assert receipt == (Path("bases"), "b" * 64) and commit == "a" * 40
        return {"built": False}

    monkeypatch.setattr(oft.updates, "revision", lambda *_: "a" * 40)
    monkeypatch.setattr(oft, "MaterialCatalog", lambda p, h, scratch: SimpleNamespace(scratch=scratch))
    monkeypatch.setattr(oft, "review", fake_review)
    oft.main(["--material-catalog", "data", "--catalog-sha256", "c" * 64, "--scratch-directory", str(tmp_path),
              "--scratch-free-bytes", "10", "--base-inputs", "bases", "b" * 64, "--max-base-tar-bytes", "123"])
    assert json.loads(capsys.readouterr().out) == {"built": False}
    assert not scratch[0].exists()
