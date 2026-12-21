"""Exercise the offline Octo role without importing wheels or opening a Docker socket."""

from hashlib import sha256
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import octo_candidate as octo


def read(name):
    return (octo.build.ROOT / name).read_bytes()


def inventory():
    python, checksum, versions, hashes, _, _ = octo.wheels.candidates(octo.ROLE, Path.read_bytes)
    extras = octo.wheels.octo_extras(Path.read_bytes, versions)
    result = dict(role=octo.ROLE, target="linux/amd64", python=python, present=dict.fromkeys(versions, "wheel"),
                  wheel_lock_sha256=checksum, wheel_pins=len(hashes), packages=len(versions), requested_extras=extras,
                  selected_extras={**extras, "etils": ["epath", "epy"]}, missing_sha256={}, unresolved={},
                  base_dependency_conflicts=[], extra_dependency_conflicts=[], unverified_extras={},
                  source_products_unlocked=["ml-collections"], present_payloads_checked=True)
    return octo.recipe(read), result, versions, hashes


def test_runtime_lock_keeps_native_jax_extras_and_pinned_build_tools():
    spec, report, versions, hashes = inventory()
    rows = octo.build.locked_wheel_requirements(octo.runtime_lock(spec, report, versions, hashes))
    assert len(rows) == len(versions) == 100
    by_name = {line.split("==")[0]: line for line in rows}
    assert by_name["jax[cuda12_pip]"].startswith("jax[cuda12_pip]==0.4.20 ")
    assert "etils[epath,epy]" in by_name and "jaxlib==0.4.20+cuda12.cudnn89" in by_name["jaxlib"]
    assert by_name["ml-collections"].endswith(spec["product"]["sha256"])
    assert {"wheel", "setuptools"} <= by_name.keys() and "octo" not in by_name


@pytest.mark.parametrize("field,change", [("present_payloads_checked", False), ("selected_extras", {}),
                                           ("missing_sha256", {"jaxlib": "0" * 64}), ("unresolved", {"x": {}}),
                                           ("base_dependency_conflicts", ["x"]), ("extra_dependency_conflicts", ["y"]),
                                           ("present", {}), ("role", "bench-simpler"), ("source_products_unlocked", [])])
def test_incomplete_package_closure_is_rejected(field, change):
    spec, report, versions, hashes = inventory()
    report[field] = change
    with pytest.raises(ValueError):
        octo.runtime_lock(spec, report, versions, hashes)


def test_product_hash_is_bound_to_source_and_final_worker_lock():
    spec, report, versions, hashes = inventory()
    spec["product"]["source_sha256"] = "a" * 64
    with pytest.raises(ValueError):
        octo.recipe(lambda name: json.dumps(spec).encode() if name == octo.CONFIG else read(name))
    spec = octo.recipe(read)
    spec["product"]["sha256"] = "c" * 64
    with pytest.raises(ValueError):
        octo.runtime_lock(spec, report, versions, hashes)


def test_tampered_local_wheel_cannot_reach_installer(tmp_path):
    spec, report, versions, _ = inventory()
    row = spec["product"]
    (tmp_path / row["filename"]).write_bytes(b"x" * row["bytes"])
    with pytest.raises(ValueError, match="Changed ml-collections"):
        octo.stage_product(tmp_path, tmp_path / "stage", spec, versions, report["selected_extras"])


@pytest.mark.parametrize("fault", ["changed", "extra", "absent", None])
def test_only_the_two_pinned_doc_members_can_overlap(tmp_path, fault):
    names = {"ml-collections": b"short", "optax": b"another"}
    files = []
    for name, data in names.items():
        path = tmp_path / (name + ".whl")
        with ZipFile(path, "w") as archive:
            if fault != "absent":
                archive.writestr("docs/conf.py", data if fault != "changed" else b"other")
            archive.writestr(name + "/__init__.py", b"")
            if fault == "extra":
                archive.writestr("common/__init__.py", b"")
        files.append(path)
    expected = {name: sha256(data).hexdigest() for name, data in names.items()}
    if fault:
        with pytest.raises(ValueError):
            octo.shared_documentation(*files, expected)
    else:
        assert octo.shared_documentation(*files, expected) == expected


def test_probe_records_the_retained_doc_without_allowing_imports(tmp_path):
    probe = runpy.run_path(str(octo.build.ROOT / octo.PROBE))
    path = tmp_path / "docs/conf.py"
    path.parent.mkdir()
    path.write_bytes(b"original")
    assert probe["documentation_owner"](path, {"optax": sha256(b"original").hexdigest()}) == "optax"
    path.write_bytes(b"altered")
    with pytest.raises(ValueError):
        probe["documentation_owner"](path, {"optax": sha256(b"original").hexdigest()})
    check = probe["deny_documentation"]
    check("open", (str(path.parent / "unrelated.py"),))
    check("open", (5,))
    for event, args in [("open", (str(path),)), ("import", ("docs.conf",)),
                        ("open", (b"/tmp/docs/__pycache__/conf.cpython-310.pyc",))]:
        with pytest.raises(ValueError):
            check(event, args)


def test_probe_requires_exact_module_origin(tmp_path):
    probe = runpy.run_path(str(octo.build.ROOT / octo.PROBE))
    for directory in ("one", "other"):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "model.py").touch()
    model = SimpleNamespace(__file__=tmp_path / "one/model.py")
    probe["require_source"](model, tmp_path / "one", "model.py")
    with pytest.raises(ValueError):
        probe["require_source"](model, tmp_path / "other", "model.py")


def test_no_other_held_stage_or_simulator_payload_is_used(tmp_path):
    for name in (octo.DOCKERFILE, octo.FRAGMENT, octo.PROBE):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(read(name))
    digest = octo.dockerfile(tmp_path, read)
    body = (tmp_path / octo.DOCKERFILE).read_bytes()
    assert sha256(body).hexdigest() == digest
    stage = body.split(b"FROM native-runtime AS octo-candidate\n")[1]
    probe = stage.index(b"config/kubernetes/images/native_octo.py")
    setup = b"RUN --network=none sh config/kubernetes/images/native_worker.sh"
    assert stage.index(b"USER root") < stage.index(setup) < stage.index(b"USER 1000:1000") < probe
    assert b"USER root" not in stage[probe:]
    assert b" AS oft-candidate" not in body and b" AS simpler-bench" not in body
    assert b"inspect_interpreter" in body and b"/policy-octo/bin/python -I -B" in body
    assert b"install_native.py --install-sources" in body and b"USER 1000:1000" in body
    with pytest.raises(ValueError):
        octo.dockerfile(tmp_path, read)


def test_reassembly_is_scoped_to_one_offline_product_directory(tmp_path):
    options = SimpleNamespace(role=octo.ROLE, octo_products=tmp_path, source_receipt=None)
    report = {"role": octo.ROLE, "schema": octo.SCHEMA}
    octo.validate_scope(options, report)
    options.source_receipt = tmp_path / "external"
    with pytest.raises(ValueError):
        octo.validate_scope(options, report)
    options.source_receipt = None
    options.octo_products = None
    with pytest.raises(ValueError):
        octo.validate_scope(options, report)
