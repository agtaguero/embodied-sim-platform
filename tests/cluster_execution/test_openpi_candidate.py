"""Hold both OpenPI candidates to the reference inventory, products and isolated import paths."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from scripts.dev import openpi_candidate as candidate


BASE, FORK = candidate.check.BASE_ROLE, candidate.check.FORK_ROLE
products = candidate.products


def read(path):
    return (candidate.build.ROOT / path).read_bytes()


def selection(role):
    fork = role == FORK
    number = 206 if fork else 203
    key = "robocasa_reference" if fork else "base"
    chosen = dict(metadata_conflicts=[], missing=[], package_count=number, wheel_count=number - 5,
                  wheel_metadata_checked=number - 5, unlocked_products=sorted(products.NAMES),
                  declaration_conflicts=deepcopy(products.FORK_CONFLICTS) if fork else {"openpi": {}, "openpi-client": {}})
    return dict(roles=[role], verified_indexed_payloads=True, missing=[], source={"projection": {"checked": True}},
                lerobot={"source_verified": True, "candidates": {key: {}}},
                robocasa={"declaration_basis": key}, candidates={key: chosen})


@pytest.mark.parametrize("role", [BASE, FORK])
def test_full_reference_metadata_required(role):
    inputs = selection(role)
    key, item = products.select(inputs, role)
    assert key == ("robocasa_reference" if role == FORK else "base")
    for updates in ({"missing": ["evdev"]}, {"wheel_metadata_checked": item["wheel_count"] - 1},
                    {"declaration_conflicts": {}}, {"metadata_conflicts": ["conflict"]}):
        invalid = deepcopy(inputs)
        invalid["candidates"][key].update(updates)
        with pytest.raises(ValueError):
            products.select(invalid, role)
    inputs["lerobot"]["source_verified"] = False
    with pytest.raises(ValueError):
        products.select(inputs, role)


def test_fork_declared_dependencies_cannot_be_silently_replaced():
    inputs = selection(FORK)
    inputs["robocasa"]["declaration_basis"] = "robocasa_upstream"
    with pytest.raises(ValueError):
        products.select(inputs, FORK)
    inputs = selection(FORK)
    inputs["candidates"]["robocasa_reference"]["declaration_conflicts"]["openpi-client"].clear()
    with pytest.raises(ValueError):
        products.select(inputs, FORK)


def product_inputs():
    raw = candidate.check.LOCK.read_bytes()
    source_lock = json.loads(candidate.check.lerobot.LOCK.read_bytes())
    distributions = {}
    for filename, digest in json.loads(raw)["shared"].items():
        if filename.endswith(".tar.gz"):
            name, version = candidate.check.parse_sdist_filename(filename)
            distributions[name] = dict(sha256=digest, version=str(version))
    return dict(lock_sha256=sha256(raw).hexdigest(), distributions=distributions,
                lerobot=dict(content_sha256=source_lock["content_sha256"], version="0.1.0"))


@pytest.mark.parametrize("drift", ["digest", "version", "architecture", "size", "inputs", "source"])
def test_products_locked_to_sources_backend_and_target(drift):
    raw = read(products.LOCK)
    inputs = product_inputs()
    tools = dict(lock_sha256=sha256(candidate.check.TOOLS_LOCK.read_bytes()).hexdigest())
    rows = products.pins(raw, inputs, tools)
    assert rows.keys() == {"antlr4-python3-runtime", "evdev", "lerobot"}
    doc = json.loads(raw)
    evdev = doc["wheels"]["evdev"]
    if drift == "architecture":
        evdev["filename"] = evdev["filename"].replace("x86_64", "aarch64")
    elif drift == "size":
        evdev["bytes"] = True
    elif drift == "version":
        evdev["filename"] = evdev["filename"].replace("1.9.2", "1.9.3")
    elif drift == "digest":
        tools["lock_sha256"] = "0" * 64
    elif drift == "source":
        inputs["lerobot"]["content_sha256"] = "0" * 64
    else:
        inputs["lock_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        products.pins(json.dumps(doc), inputs, tools)


def test_untrusted_local_product_bytes_block_before_metadata(tmp_path):
    row = json.loads(read(products.LOCK))["wheels"]["evdev"]
    inputs = product_inputs()
    inputs["source"] = {"projects": {}}
    (tmp_path / row["filename"]).write_bytes(b"a" * row["bytes"])
    line = "package==1 --hash=sha256:" + "1" * 64
    chosen = dict(selected_extras={}, wheel_requirements=[line],
                  wheel_requirements_sha256=sha256((line + "\n").encode()).hexdigest())
    with pytest.raises(ValueError, match="digest"):
        products.stage(tmp_path, tmp_path / "stage", {"evdev": row}, inputs, chosen)


@pytest.mark.parametrize("role", [BASE, FORK])
def test_scope_binds_receipt_only_for_the_fork(role, tmp_path):
    fork = role == FORK
    options = SimpleNamespace(role=role, source_receipt=tmp_path / "receipt" if fork else None, openpi_products=tmp_path)
    report = dict(schema=candidate.SCHEMA, role=role, policy_source={} if fork else None)
    candidate.validate_scope(options, report)
    options.source_receipt = None if fork else tmp_path / "receipt"
    with pytest.raises(ValueError):
        candidate.validate_scope(options, report)
    options.openpi_products = None
    with pytest.raises(ValueError):
        candidate.validate_scope(options, report)


def test_unregistered_fragment_uses_only_locked_common_stages(tmp_path):
    for path in (candidate.DOCKERFILE, candidate.FRAGMENT, candidate.PROBE):
        dest = tmp_path / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(read(path))
    (tmp_path / "native-materials").mkdir()
    digest = candidate.dockerfile(tmp_path, read)
    body = (tmp_path / candidate.DOCKERFILE).read_bytes()
    assert sha256(body).hexdigest() == digest
    assert (tmp_path / "native-materials/platform-root").read_bytes() == read(".sim-platform-root")
    assert b" AS oft-candidate" not in body and b" AS robocasa-bench" not in body
    deps, runtime = body.split(b"FROM native-dependencies AS native-runtime\n")
    assert b"install_native.py --install-sources" in deps and b"COPY config /app/config" not in deps
    assert b"COPY config /app/config" in runtime and b"install_native.py --verify-sources" in runtime
    assert b"--target=/tmp/backend" in body and b"--require-hashes" in body and b"--no-index" in body
    assert body.count(b"install_native.py --install-sources") == 1
    public_lock = b"COPY --chmod=0444 native-materials/locks/*.txt /opt/native-build/locks/"
    assert body.count(public_lock) == 1 and body.index(public_lock) < body.index(b"USER 1000:1000")
    assert b'Path("/opt/native-build/locks") / (family + ".txt")' in read(candidate.PROBE)
    for target in candidate.TARGETS.values():
        stage = body.split(("FROM native-runtime AS " + target + "\n").encode())[1].split(b"\nFROM ")[0]
        assert b"RUN --network=none" in stage and b"native_openpi.py" in stage
    with pytest.raises(ValueError, match="boundary"):
        candidate.dockerfile(tmp_path, read)


def test_worker_import_sources_cannot_mix_fork_and_base(monkeypatch, tmp_path):
    probe = runpy.run_path(str(candidate.build.ROOT / candidate.PROBE))
    module = SimpleNamespace(__file__=str(tmp_path / "src/openpi/__init__.py"))
    client = SimpleNamespace(__path__=[str(tmp_path / "packages/openpi-client/src")])
    modules = {"openpi": module, "openpi_client": client}
    monkeypatch.setitem(probe["verify_modules"].__globals__, "sys", SimpleNamespace(modules=modules))
    probe["verify_modules"](tmp_path)
    modules["openpi_client.image_tools"] = SimpleNamespace(__file__=str(Path("/other/image_tools.py")))
    with pytest.raises(ValueError, match="source"):
        probe["verify_modules"](tmp_path)


@pytest.mark.parametrize("family,expected", [("policy-pi05", 203), ("policy-pi05-robocasa", 206)])
def test_worker_checks_exact_packages_without_leaked_backends(family, expected, monkeypatch):
    probe = runpy.run_path(str(candidate.build.ROOT / candidate.PROBE))
    specifications = candidate.build.ROOT / candidate.updates.SPECS
    base = json.loads((specifications / "policy-pi05/installed-packages.json").read_bytes())
    installed = {p["name"]: p["version"] for p in base["packages"]}
    installed["pip"] = "frontend"
    if family.endswith("robocasa"):
        installed.update({"pytest": "8.3.5", "pluggy": "1.6.0", "iniconfig": "2.1.0"})

    def distributions():
        return [SimpleNamespace(metadata={"Name": n}, version=v) for n, v in installed.items()]

    monkeypatch.setitem(probe["packages"].__globals__, "metadata", SimpleNamespace(distributions=distributions))
    monkeypatch.setitem(probe["packages"].__globals__, "platform", SimpleNamespace(python_version=lambda: "3.11.16"))
    assert probe["packages"](specifications, family) == expected
    installed["hatchling"] = "1.27.0"
    with pytest.raises(ValueError, match="package drift"):
        probe["packages"](specifications, family)
