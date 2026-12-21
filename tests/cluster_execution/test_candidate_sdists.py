"""Exercise sdist review and worker boundaries entirely offline, without running package code or Docker."""

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import build_candidate_sdists as driver, sdist_products as products, sdist_worker


def source(*, name="idna-ssl", paths=()):
    root = name + "-1.1.0"
    entries = [("PKG-INFO", f"Name: {name}\nVersion: 1.1.0\n".encode()),
               ("setup.py", b"raise AssertionError('source code must not run')\n")]
    if name == "idna-ssl":
        entries += [("idna_ssl.py", b"pass\n"), ("LICENSE", b"source license"),
                    ("idna_ssl.egg-info/requires.txt", b"idna>=2.0\n")]
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for path, payload in [*entries, *paths]:
            member = tarfile.TarInfo(root + "/" + path)
            if payload is None:
                member.type = tarfile.SYMTYPE
                member.linkname = "LICENSE"
                archive.addfile(member)
            else:
                member.size = len(payload)
                archive.addfile(member, BytesIO(payload))
    raw = stream.getvalue()
    return dict(filename=root + ".tar.gz", bytes=len(raw), sha256=sha256(raw).hexdigest(),
                name=name, version="1.1.0"), raw


def test_append_verified_source_and_reuse_receipts(tmp_path):
    from scripts.dev import fetch_candidate_wheels as transfer, ingest_candidate_wheels as intake

    row, data = source()
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    material = stage / row["filename"]
    material.write_bytes(data)
    proof = intake.verify_source(material, row)
    assert proof["source_sha256"] == row["sha256"] and proof["name"] == row["name"]
    store = tmp_path / "library"
    catalog = store / "manifests/base/catalog.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps(dict(schema="sim-local.materials-catalog.v1", batch="base", items={}, objects={})))
    base = intake.MaterialCatalog(catalog, sha256(catalog.read_bytes()).hexdigest(), None)
    review = dict(source_commit="a" * 40, roles=["bench-robodojo"], append_bytes=len(data))
    addition = intake.append(catalog, base, review, stage, [row], 1)
    updated = store / "manifests" / addition["batch"] / "catalog.json"
    current = intake.MaterialCatalog(updated, addition["catalog_sha256"], None)
    assert current.sdists == {row["filename"]: row["sha256"]} and not current.wheels
    assert current.blob(row["sha256"]).read_bytes() == material.read_bytes()
    row = {k: row[k] for k in ("filename", "sha256", "bytes")}
    receipt = dict(row, source_csv_sha256="b" * 64, http=200, redirects=0)
    material.with_name(material.name + ".json").write_text(json.dumps(receipt))
    material.unlink()
    missing, saved = transfer.pending(stage, [dict(row, roles="bench-robodojo")], "b" * 64, catalog=current)
    assert not missing and saved == {row["filename"]: current.blob(row["sha256"])}


def sample():
    pin, data = source()
    profile = products.source_profile(pin, data)
    prefix = profile["stem"] + ".dist-info/"
    files = {
        "idna_ssl.py": (b"pass\n", False),
        prefix + "top_level.txt": (b"idna_ssl\n", False),
        prefix + "licenses/LICENSE": (b"source license", False),
        prefix + "METADATA": (b"Name: idna_ssl\nVersion: 1.1.0\nRequires-Dist: idna>=2.0\n", False),
        prefix + "WHEEL": (b"Wheel-Version: 1.0\nGenerator: setuptools (80.9.0)\n"
                           b"Root-Is-Purelib: true\nTag: py3-none-any\n", False),
    }
    return profile, files


def encoded(profile, files):
    return products.formats._write(files, profile["stem"], 1700000000)


@pytest.mark.parametrize("paths", [
    [("idna_ssl.py", b"repeated")], [("../bad", b"escape")], [("linked", None)],
    [("setup.py/child", b"invalid")], [("big", b"a" * products.EXPANDED_LIMIT)],
])
def test_sources_are_bounded_canonical_files(paths):
    with pytest.raises(ValueError):
        products.source_profile(*source(paths=paths))


def test_archive_metadata_backend_and_noexec_evdev_output():
    pin, raw = source()
    with pytest.raises(ValueError, match="identity"):
        products.source_profile(pin, raw + b"x")
    files = [("src/evdev/__init__.py", b""), ("src/evdev/ecodes.py", b"placeholder"),
             ("src/evdev/ecodes_runtime.py", b"runtime")]
    pyproject = b'[build-system]\nrequires=["setuptools>=61.0"]\nbuild-backend="setuptools.build_meta"\n'
    profile = products.source_profile(*source(name="evdev", paths=files + [("pyproject.toml", pyproject)]))
    assert profile["files"]["evdev/ecodes.py"] == sha256(b"runtime").hexdigest()
    assert profile["tag"] == "cp311-cp311-linux_x86_64"
    with pytest.raises(ValueError, match="Build requirements"):
        products.source_profile(*source(name="evdev", paths=files + [("pyproject.toml", pyproject.replace(b"61", b"91"))]))


@pytest.mark.parametrize("case", ["ok", "code", "license", "extra", "metadata", "version", "record", "size"])
def test_wheel_binds_code_license_dependencies_and_record(case):
    profile, files = sample()
    prefix = profile["stem"] + ".dist-info/"
    if case == "code":
        files["idna_ssl.py"] = (b"changed", False)
    if case == "license":
        del files[prefix + "licenses/LICENSE"]
    if case == "extra":
        files["sitecustomize.py"] = (b"pass", False)
    if case == "metadata":
        files[prefix + "METADATA"] = (b"Name: idna-ssl\nVersion: 1.1.0\n", False)
    data = encoded(profile, files)
    if case == "record":
        stream = BytesIO(data)
        with ZipFile(stream, mode="a") as wheel:
            wheel.writestr("extra", b"untracked")
        data = stream.getvalue()
    if case == "size":
        data += b"x" * products.WHEEL_LIMIT
    versions = {"idna": "1.9" if case == "version" else "3.10", "idna-ssl": "1.1.0"}
    args = data, profile, "3.11", versions, "80.9.0"
    if case == "ok":
        report = products.product(*args)
        assert report["sha256"] == sha256(data).hexdigest() and report["bound_files"] == 3
    else:
        with pytest.raises(ValueError):
            products.product(*args)


def shared_object():
    header = products.libero_abi.HEADER
    section = products.SECTION
    strings = b"\0PyInit_test\0libc.so.6\0"
    symbol = products.SYMBOL.pack(1, 0x12, 0, 1, 0, 0)
    dynamic = products.libero_abi.DYNAMIC.pack(1, strings.index(b"libc")) + bytes(products.libero_abi.DYNAMIC.size)
    data = header.pack(b"\x7fELF\x02\x01\x01", 3, 62, 1, 0, 0, header.size, 0, header.size, 0, 0, section.size, 4, 1)
    offset = len(data) + 4 * section.size
    for kind, payload, width in ((0, b"", 0), (3, strings, 0), (11, symbol, len(symbol)), (6, dynamic, 16)):
        data += section.pack(0, kind, 0, 0, offset, len(payload), 1, 0, 1, width)
        offset += len(payload)
    return data + strings + symbol + dynamic


def test_native_extensions_require_expected_abi_entry_and_library():
    data = shared_object()
    assert products._extension(data, "pkg/test") == ["libc.so.6"]
    for payload in (b"not ELF", data[:-2], data.replace(b"libc", b"evil"), data.replace(b"PyInit_test", b"PyInit_faux")):
        with pytest.raises(ValueError):
            products._extension(payload, "pkg/test")


@pytest.fixture
def inspected():
    profile, _ = sample()
    config = dict(sources={"idna-ssl": dict(wheel=profile["wheel"], role="role", python="3.11")},
                  backend={"setuptools": "80.9.0"}, toppra_tools={})
    runtime = dict(pins={"idna": "1" * 64}, versions={"idna-ssl": "1.1.0", "idna": "3.10"})
    plan = dict(config=config, images={"3.11": {"config": "sha256:" + "d" * 64}},
                inputs={"role": dict(products=["idna-ssl"], separate_products=[], unresolved={})})
    return dict(profiles={"idna-ssl": profile}, runtimes={"role": runtime}, plan=plan, compiler=None)


@pytest.mark.parametrize("case", ["ok", "incomplete", "separate", "changed", "aliased", "same_container"])
def test_drafts_require_independent_identical_outputs_and_complete_coverage(tmp_path, inspected, case):
    profile, files = sample()
    inputs = inspected["plan"]["inputs"]["role"]
    if case == "incomplete":
        inputs["unresolved"] = {"triton": {"reason": "origin-conflict"}}
    if case == "separate":
        inputs["separate_products"] = ["antlr4-python3-runtime"]
    containers = {"first-3.11": "2" * 64, "repeat-3.11": ("2" if case == "same_container" else "3") * 64}
    for run in driver.isolated.RUNS:
        (tmp_path / run).mkdir()
        target = tmp_path / run / profile["wheel"]
        if run == "repeat" and case == "aliased":
            target.hardlink_to(tmp_path / "first" / profile["wheel"])
        else:
            target.write_bytes(encoded(profile, files) + (b"x" if case == "changed" and run == "repeat" else b""))
    args = inspected, tmp_path, containers, "a" * 40, "b" * 64, 0
    proposal = tmp_path / "proposal"
    if case in {"changed", "aliased", "same_container"}:
        with pytest.raises(ValueError):
            driver.compare(*args)
        assert not proposal.exists()
        return
    report = driver.compare(*args)
    assert report == json.loads((proposal / "review.json").read_bytes())
    assert not report["runtime_wheels_checked"] and not report["qualified"] and not report["release_eligible"]
    assert (proposal / profile["wheel"]).read_bytes() == encoded(profile, files)
    versions, pins = driver.wheels.wheel_pins((proposal / "proposed.lock").read_bytes())
    assert versions == {"idna-ssl": "1.1.0"} and pins["idna-ssl"] == sha256(encoded(profile, files)).hexdigest()
    draft = proposal / "role.wheels.lock.txt"
    if case == "ok":
        versions, pins = driver.wheels.wheel_pins(draft.read_bytes())
        assert versions == inspected["runtimes"]["role"]["versions"] and pins["idna"] == "1" * 64
    else:
        assert not draft.exists() and not report["draft_locks"]


@pytest.mark.parametrize("case", ["ok", "timeout", "missing", "cleanup", "cancel"])
def test_worker_is_cpu_only_and_always_removed(tmp_path, inspected, monkeypatch, case):
    calls = []
    identity = "f" * 64

    def request(args, **kwargs):
        calls.append(args)
        if args[1] == "create":
            return identity
        assert args == ["docker", "container", "rm", "--force", identity]
        return "" if case == "cleanup" else identity

    def capture(container):
        assert container == identity
        if case == "timeout":
            raise TimeoutError
        if case == "cancel":
            raise SystemExit(143)
        return {} if case == "missing" else {"idna-ssl": base64.b64encode(b"data").decode()}

    monkeypatch.setattr(driver.subprocess, "check_output", request)
    monkeypatch.setattr(driver.isolated, "_capture", capture)
    args = tmp_path, "0" * 64, inspected["plan"], "repeat", "3.11", tmp_path
    if case == "ok":
        assert driver.run(*args) == identity
        assert (tmp_path / inspected["profiles"]["idna-ssl"]["wheel"]).read_bytes() == b"data"
    else:
        with pytest.raises({"timeout": TimeoutError, "cancel": SystemExit}.get(case, ValueError)):
            driver.run(*args)
    create, _ = calls
    assert {"--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--user=1000:1000",
            "--entrypoint=/usr/local/bin/python3.11", f"type=bind,src={tmp_path},dst=/input,readonly"} <= set(create)
    assert "--gpus" not in create and create.count("--mount") == 1


def test_dry_run_reads_only_and_worker_refuses_unconfined_host(tmp_path, inspected, monkeypatch):
    monkeypatch.setattr(driver, "inspect", lambda *args: inspected)
    monkeypatch.setattr(driver.docker, "engine_lock", lambda: pytest.fail("unexpected Docker action"))
    args = SimpleNamespace(checksum="b" * 64), None, [], "a" * 40, None, 1, None, tmp_path / "out", 0
    assert not driver.execute(*args, compile_wheels=False)["built"]
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(sdist_worker.sys, "argv", ["worker", "first", "3.11", "a" * 64])
    monkeypatch.setattr(sdist_worker.sys, "flags", SimpleNamespace(isolated=False))
    with pytest.raises(ValueError, match="isolated"):
        sdist_worker.main()


def test_tool_staging_rechecks_hash_paths_and_reserve(tmp_path, monkeypatch, inspected):
    wheel = tmp_path / "tool"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("../escape", b"x")
    inspected["plan"]["tools"] = {"cython": {"bytes": wheel.stat().st_size, "sha256": sha256(wheel.read_bytes()).hexdigest()}}
    store = SimpleNamespace(blob=lambda _: wheel)
    args = store, Path.read_bytes, inspected, None, tmp_path, 0
    with pytest.raises(ValueError, match="wheel member"):
        driver.stage(*args)
    wheel.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Changed"):
        driver.stage(*args)
    monkeypatch.setattr(driver, "inspect", lambda *args: inspected)
    monkeypatch.setattr(driver.os, "getuid", lambda: 1000)
    monkeypatch.setattr(driver.shutil, "disk_usage", lambda _: SimpleNamespace(free=512 * 1024**2))
    with pytest.raises(ValueError, match="space"):
        driver.execute(store, None, [], "a" * 40, None, 1, None, tmp_path / "output", 1, compile_wheels=True)


def test_roles_and_build_tools_match_current_locks():
    for role, expected in products.ROLES.items():
        python, _, _, _, archives, _ = driver.wheels.candidates(role, Path.read_bytes)
        assert expected <= archives.keys()
        if expected & products.EXTENSIONS.keys():
            assert python == "3.11"
    versions, hashes = driver.wheels.wheel_pins((driver.build.ROOT / driver.EXTRA).read_bytes())
    assert versions == {"cython": "0.29.37"} and len(hashes) == 1
