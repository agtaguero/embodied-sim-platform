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


def test_registered_build_matches_the_reviewed_lock_and_sparse_sources():
    args = SimpleNamespace(capability="native", role=None, native_build=Path(octo.DESCRIPTOR))
    descriptor, role, target = octo.build.native_recipe(args, octo.build.ROOT)
    assert (descriptor, role, target) == (octo.build.ROOT / octo.DESCRIPTOR, octo.ROLE, octo.TARGET)
    spec, report, versions, hashes = inventory()
    lock = octo.runtime_lock(spec, report, versions, hashes)
    selected = octo.sources.selection(read, role)
    digest = octo.check_image(octo.build.ROOT, read, spec, selected, lock)
    assert digest == sha256(read(octo.DOCKERFILE)).hexdigest()
    image = json.loads(descriptor.read_bytes())
    assert image["sources"] == selected
    runtime, = image["runtimes"]
    assert octo.build.recipe_lock(descriptor, runtime["lock"]) == lock
    assert runtime["editable_source"] == {"directory": "policy-octo-source",
                                         "distribution": "octo", "version": "0.0.0"}
    assert runtime["resolve_after_editables"] is True
    args.role = "bench-simpler"
    with pytest.raises(ValueError):
        octo.build.native_recipe(args, octo.build.ROOT)


@pytest.mark.parametrize("fault", ["source", "provider", "extra", "dockerfile", "account"])
def test_review_rejects_changed_registered_inputs(tmp_path, fault):
    spec, report, versions, hashes = inventory()
    lock = octo.runtime_lock(spec, report, versions, hashes)
    selected = octo.sources.selection(read, octo.ROLE)
    for name in (octo.DESCRIPTOR, octo.LOCK, octo.DOCKERFILE, octo.PROBE, octo.ACCOUNT):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(read(name))
    if fault in ("source", "provider"):
        path = tmp_path / octo.DESCRIPTOR
        image = json.loads(path.read_bytes())
        if fault == "source":
            image["sources"][1]["paths"].append("ManiSkill2_real2sim")
        else:
            image["runtimes"][0]["editable_source"]["directory"] = "simpler-source"
        path.write_text(json.dumps(image))
    elif fault == "extra":
        (tmp_path / octo.LOCK).write_bytes(lock.replace(b"jax[cuda12_pip]", b"jax"))
    else:
        (tmp_path / (octo.DOCKERFILE if fault == "dockerfile" else octo.ACCOUNT)).write_bytes(b"changed")
    # Check both a divergent commit and an alteration after archiving.
    reader = (lambda name: (tmp_path / name).read_bytes()) if fault in ("source", "provider", "extra") else read
    with pytest.raises(ValueError, match="Changed Octo image"):
        octo.check_image(tmp_path, reader, spec, selected, lock)


def test_policy_uses_only_the_shared_runtime_and_checks_as_the_worker():
    body = read(octo.DOCKERFILE)
    stage = body.split(b"FROM native-runtime AS octo-candidate\n", 1)[1].split(b"\nFROM ", 1)[0]
    probe = stage.index(b"config/kubernetes/images/native_octo.py")
    setup = b"RUN --network=none sh config/kubernetes/images/native_worker.sh"
    assert stage.index(b"USER root") < stage.index(setup) < stage.index(b"USER 1000:1000") < probe
    assert b"USER root" not in stage[probe:] and b"COPY" not in stage and b"ADD " not in stage
    assert b"inspect_interpreter" in stage and b"/policy-octo/bin/python -I -B" in stage
    assert all(line.startswith(b"RUN --network=none ") for line in stage.splitlines() if line.startswith(b"RUN "))
    assert json.loads(stage.split(b"ENTRYPOINT ", 1)[1].splitlines()[0]) == ["python", "-m", "local_platform.cluster_pod"]


@pytest.mark.parametrize("fault", ["wheel", "editable", "lock", "resolution"])
def test_probe_requires_the_registered_product_and_editable(tmp_path, fault):
    check = runpy.run_path(str(octo.build.ROOT / octo.PROBE))["check_runtime"]
    pins = octo.recipe(read)
    row, = json.loads(read(octo.DESCRIPTOR))["runtimes"]
    product = pins["product"]
    row["staged_wheels"] = {product["filename"]: product["sha256"]}
    lock = tmp_path / "locks/policy-octo.txt"
    lock.parent.mkdir()
    lock.write_bytes(read(octo.LOCK))
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"runtimes": [row]}))
    check(tmp_path, pins)
    if fault == "wheel":
        row["staged_wheels"][product["filename"]] = "0" * 64
    elif fault == "editable":
        row["editable_source"]["distribution"] = "other"
    elif fault == "resolution":
        row["resolve_after_editables"] = False
    else:
        lock.write_bytes(b"changed")
    inventory.write_text(json.dumps({"runtimes": [row]}))
    with pytest.raises(ValueError, match="Octo runtime"):
        check(tmp_path, pins)


def test_probe_checks_simpler_action_code_without_the_simulator(tmp_path, monkeypatch):
    from local_platform.evaluation_protocols import catalog

    probe = runpy.run_path(str(octo.build.ROOT / octo.PROBE))
    spec = json.loads(read(octo.FAMILY + "source.json"))
    policy = spec["native_policy"]
    source, bridge = tmp_path / "octo", tmp_path / "simpler"
    rows = []
    for key, root, ref, names in (("octo", source, spec, spec["files"]),
                                   ("simpler", bridge, policy, (policy["path"], probe["ACTION"]))):
        files = []
        for name in names:
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(name)
            digest = sha256(path.read_bytes()).hexdigest()
            files.append({"path": name, "sha256": digest})
            if key == "octo":
                spec["files"][name] = digest
            elif name == policy["path"]:
                policy["sha256"] = digest
        rows.append(dict(id=key, revision=ref["revision"], repository=ref["repository"], files=files))
    rows[1]["files"].append({"path": "scripts/octo_bridge.sh", "sha256": "0" * 64})
    monkeypatch.setattr(catalog, "get_protocol", lambda _: {"sources": rows})
    probe["check_sources"](spec, source, bridge)
    (bridge / probe["ACTION"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="action_ensemble"):
        probe["check_sources"](spec, source, bridge)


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
