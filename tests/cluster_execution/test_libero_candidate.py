"""Reassemble synthetic wheel products without running submitted code or a container."""

import base64
from hashlib import sha256
import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import libero_candidate as candidate
from .test_build_libero_products import encoded, sample_inspection


@pytest.fixture
def outputs(tmp_path):
    inspected = sample_inspection()

    def read(name):
        return (candidate.build.ROOT / name).read_bytes()

    numpy = tmp_path / "numpy-1.26.0-py3-none-any.whl"
    with ZipFile(numpy, "w") as out:
        out.writestr("numpy-1.26.0.dist-info/METADATA", "Name: numpy\nVersion: 1.26.0\n")
    inspected["inputs"]["wheels"]["numpy==1.26.0"] = dict(
        filename=numpy.name, sha256=sha256(numpy.read_bytes()).hexdigest())
    inspected["image"]["sources"] = candidate.evaluation_sources.selection(read, candidate.ROLE)
    source, = inspected["image"]["sources"]
    inspected["inputs"]["source_revision"] = candidate.build.native_source_record(source, read)[0]["commit"]
    inspected["bases"] = {}
    folder = tmp_path / "outputs"
    for index, name in enumerate(candidate.products.RUNS):
        (folder / name).mkdir(parents=True)
        for pkg, data in encoded(index).items():
            (folder / name / inspected["profiles"][pkg]["wheel"]).write_bytes(base64.b64decode(data))
    ids = {"first": "1" * 64, "repeat": "2" * 64}
    report = candidate.products.compare(folder, inspected, "a" * 40, ids, folder / "proposal", 0)
    pin = sha256((folder / "proposal/review.json").read_bytes()).hexdigest()
    return folder, pin, inspected, candidate.products.product_lock(report)


@pytest.mark.parametrize("case", [
    "ok", "pin", "raw", "alias", "outer-extra", "extra", "wheel", "recipe", "link", "missing",
    "lock", "compiler", "receipt", "reserve",
])
def test_reassemble_only_two_pinned_complete_builds(tmp_path, outputs, case):
    directory, checksum, data, lock = outputs
    proposal = directory / "proposal"
    report = proposal / "review.json"
    wheel = data["profiles"]["egl-probe"]["wheel"]
    target = tmp_path / "private"
    if case == "pin":
        checksum = "0" * 64
    if case == "raw":
        (directory / "repeat" / wheel).write_bytes(b"changed")
    if case == "alias":
        (directory / "first" / wheel).unlink()
        (directory / "first" / wheel).hardlink_to(directory / "repeat" / wheel)
    if case == "outer-extra":
        (directory / "other").touch()
    if case == "extra":
        (proposal / "extra.whl").touch()
    if case == "wheel":
        (proposal / wheel).write_bytes(b"unverified")
    if case == "recipe":
        (proposal / "candidate-image-build.json").write_bytes(b"{}")
    if case == "link":
        (proposal / wheel).rename(tmp_path / wheel)
        (proposal / wheel).symlink_to(tmp_path / wheel)
    if case == "missing":
        report.unlink()
    if case == "lock":
        lock["wheels"]["egl-probe"]["sha256"] = "0" * 64
    if case == "compiler":
        data["plan"]["compiler_archive"] = {"sha256": "0" * 64}
    if case == "receipt":
        report.write_text(json.dumps(dict(json.loads(report.read_bytes()), qualified=True)))
        checksum = sha256(report.read_bytes()).hexdigest()
    args = directory, checksum, data, lock, target, 2**62 if case == "reserve" else 0
    if case == "ok":
        proof = candidate.verified_products(*args)
        assert proof["source_commit"] == "a" * 40 and not proof["qualified"]
        assert (target / wheel).read_bytes() == (proposal / wheel).read_bytes()
        assert not (target / wheel).samefile(proposal / wheel)
    else:
        with pytest.raises((ValueError, candidate.BadZipFile)):
            candidate.verified_products(*args)


@pytest.mark.parametrize("case", ["ok", "marker", "missing", "extra", "version", "abi", "empty"])
def test_checker_requires_complete_target_graph(tmp_path, case):
    marker = {"marker": 'python_version < "3.5"', "missing": 'python_version >= "3.10"'}.get(case)
    rows = ["Name: example", "Version: 1.0"]
    if marker:
        rows.append(f"Requires-Dist: absent; {marker}")
    if case == "extra":
        rows.append("Requires-Dist: example[other]")
    tag = "cp311-cp311-linux_x86_64" if case == "abi" else "py3-none-any"
    file = "example-1.0-" + tag + ".whl"
    with ZipFile(tmp_path / file, "w") as out:
        out.writestr("example-1.0.dist-info/METADATA", "\n".join(rows) + "\n")
    args = tmp_path, [] if case == "empty" else [file], {"example": "1.1" if case == "version" else "1.0"}
    if case in {"ok", "marker"}:
        candidate.check_dependencies(*args)
    else:
        with pytest.raises(ValueError):
            candidate.check_dependencies(*args)


def test_wrong_proof_prevents_native_staging(monkeypatch, tmp_path, outputs):
    directory, _, data, lock = outputs
    monkeypatch.setattr(candidate.products, "inspect", lambda *args: data)
    monkeypatch.setattr(candidate.shared, "prepare_platform", lambda *a, **kw: pytest.fail("unexpected staging"))
    with pytest.raises(ValueError, match="Receipt changed"):
        candidate.review(SimpleNamespace(scratch=tmp_path), lambda _: json.dumps(lock),
                         "b" * 40, 0, None, 100, directory, "0" * 64)


@pytest.mark.parametrize("fault", [None, "conflict", "origin"])
def test_native_context_receives_only_verified_products(monkeypatch, tmp_path, outputs, fault):
    directory, checksum, data, lock = outputs
    inputs = data["inputs"]
    numpy = inputs["wheels"]["numpy==1.26.0"]
    revision = inputs["source_revision"]
    cached = {numpy["filename"]: numpy["sha256"]}
    if fault == "conflict":
        cached[data["profiles"]["egl-probe"]["wheel"]] = "c" * 64
    store = SimpleNamespace(
        scratch=tmp_path, checksum=inputs["catalog_sha256"], wheels=cached,
        packs={("libero-source", revision): ("pack", "tree")}, blob=lambda _: tmp_path / numpy["filename"],
        receipt=lambda: {"sources": [dict(checkout="libero-source", commit=revision,
                                          origin="directory" if fault == "origin" else "git-pack")]},
    )
    context = tmp_path / "context"

    def read(name):
        return json.dumps(lock).encode() if name == candidate.LOCK else (candidate.build.ROOT / name).read_bytes()

    def prepare(*args, **kwargs):
        assert args[2]["present"] == {"numpy==1.26.0": numpy["filename"]}
        path = context / candidate.shared.SYSTEM
        path.parent.mkdir(parents=True)
        path.write_bytes(read(candidate.shared.SYSTEM))
        return context, {}

    source = candidate.build.native_source_record(data["image"]["sources"][0], read)[0]
    monkeypatch.setattr(candidate.products, "inspect", lambda *args: data)
    monkeypatch.setattr(candidate.shared, "prepare_platform", prepare)
    monkeypatch.setattr(candidate.build, "stage_registered_sources", lambda *a, **kw: [source])
    monkeypatch.setattr(candidate.build, "bind_editable", lambda *a: None)
    monkeypatch.setattr(candidate.build, "debian_packages", lambda *a, **kw: [])
    monkeypatch.setattr(candidate.evaluation_sources, "verify", lambda *a: {"verified": True})
    args = store, read, "b" * 40, 0, (None, "c" * 64), 100, directory, checksum
    if fault:
        with pytest.raises(ValueError, match="origin" if fault == "origin" else "Ambiguous"):
            candidate.review(*args)
        return
    report = candidate.review(*args)
    assert report["double_build_checked"] and report["checkout"]["verified"]
    assert not report["built"] and not report["release_eligible"] and not report["enrolled"]
    assert report["products_sha256"] == checksum and len(report["worker"]) == 4
    assert not list(context.rglob("review.json")) and not list(context.rglob("candidate-image-build.json"))
    for name, pin in report["worker"].items():
        assert sha256((context / "native-materials/wheels" / name).read_bytes()).hexdigest() == pin
