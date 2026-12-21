"""Candidate wheels are reviewed without changing build readiness or installing packages."""

from email.message import Message
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import check_candidate_wheels as audit


def test_build_only_inputs_do_not_change_the_robotwin_native_identity():
    from local_platform.robotwin_execution.native import platform_sources

    assert set(audit.updates.WHEEL_INPUTS["bench-robotwin"]).isdisjoint(platform_sources())


@pytest.mark.parametrize("role, packages, wheels, sources, unresolved", [
    ("bench-robocasa", 69, 69, 0, {}),
    ("bench-robotwin", 154, 153, 1, {}),
    ("bench-robodojo", 295, 289, 6, {}),
    ("policy-octo", 100, 99, 1, {}),
    ("policy-openvla-oft", 103, 103, 0, {}),
    ("policy-pi05-robodojo", 184, 182, 2, {}),
])
def test_checked_in_materials_and_unresolved_inputs_are_disjoint(role, packages, wheels, sources, unresolved):
    assert set(audit.updates.WHEEL_INPUTS) == set(audit.INVENTORIES)
    store = SimpleNamespace(wheels={}, sdists={})
    result = audit.check(store, role)
    assert result["packages"] == packages and result["wheel_pins"] == wheels
    assert len(result["source_products_unlocked"]) == sources
    assert len(result["missing_sha256"]) == sources + wheels
    assert {name: item["reason"] for name, item in result["unresolved"].items()} == unresolved
    assert not result["present"] and not result["built"] and not result["source_checkouts_checked"]
    assert result["base_dependency_conflicts"] is None


@pytest.mark.parametrize("fault", ["name", "version", "abi", "glibc", "arch", "duplicate", "wrong-tag", "none"])
def test_loaded_wheels_need_matching_digests_names_and_target_tags(fault):
    *_, wheels, _, _ = audit.candidates("bench-robocasa", Path.read_bytes)
    filename = "evdev-2.0.0-cp311-cp311-linux_x86_64.whl"
    bad = {
        "name": filename.replace("evdev", "other"), "version": filename.replace("2.0.0", "2.1.0"),
        "abi": filename.replace("cp311", "cp310"), "glibc": filename.replace("linux", "manylinux_2_37"),
        "arch": filename.replace("x86_64", "aarch64"), "wrong-tag": filename.replace("cp311-linux", "cp310-linux"),
    }
    present = {bad.get(fault, filename): wheels["evdev"]}
    if fault == "duplicate":
        present[bad["name"]] = wheels["evdev"]
    store = SimpleNamespace(wheels=present, sdists={}, blob=lambda _: pytest.fail("should not read payloads"))
    if fault != "none":
        with pytest.raises(ValueError):
            audit.check(store, "bench-robocasa")
    else:
        result = audit.check(store, "bench-robocasa")
        assert result["present"] == {"evdev": filename} and len(result["missing_sha256"]) == 68
        assert result["base_dependency_conflicts"] is None


@pytest.mark.parametrize("fault", [
    "repeated", "version", "second-hash", "wrong-role", "unresolved", "source-hash", "source-url",
    "source-size", "source-name", "source-as-wheel", "empty", "unknown-option",
])
def test_malformed_candidate_inputs_cannot_silently_drop_packages(fault):
    def read(path):
        raw = path.read_bytes()
        if path.name.endswith(".wheels.lock.txt"):
            line = raw.splitlines()[1]
            if fault == "repeated":
                return raw + line
            if fault == "version":
                return raw.replace(b"==", b"==8.", 1)
            if fault == "second-hash":
                return raw.replace(line, line + b" " + line.split()[-1])
            if fault == "source-as-wheel":
                return raw + b"toppra==0.6.3 --hash=sha256:" + b"e" * 64
        if path.name == "requirements.lock":
            if fault == "empty":
                return b""
            if fault == "unknown-option":
                return raw + b"\n--index-url https://example.invalid"
        if path.name.endswith("-sources.lock.json"):
            data = json.loads(raw)
            if fault == "wrong-role":
                data["role"] = "other"
            if fault == "unresolved":
                data["unresolved"] = [{"name": "toppra", "version": "0.6.3", "reason": "missing-digest"}]
            if fault in {"source-hash", "source-url", "source-size", "source-name"}:
                key = {"source-hash": "sha256", "source-url": "source", "source-size": "bytes",
                       "source-name": "name"}[fault]
                data["sdists"][0][key] = "bad"
            return json.dumps(data).encode()
        return raw

    with pytest.raises(ValueError):
        audit.candidates("bench-robotwin", read)


@pytest.mark.parametrize("name,version,expected", [
    ("demo", "1.2", True), ("other", "1.2", False), ("demo", "2.0", False), ("demo\nName: demo", "1.2", False),
])
def test_payload_verification_reads_wheel_metadata_without_importing(tmp_path, name, version, expected):
    filename = "demo-1.2-py3-none-any.whl"
    path = tmp_path / filename
    with ZipFile(path, "w") as archive:
        archive.writestr("demo/__init__.py", "raise RuntimeError('must not run')")
        archive.writestr("demo-1.2.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        archive.writestr("demo-1.2.dist-info/METADATA", f"Name: {name}\nVersion: {version}\n")
    digest = sha256(path.read_bytes()).hexdigest()
    store = SimpleNamespace(wheels={filename: digest}, blob=lambda _: path)
    if not expected:
        with pytest.raises(ValueError, match="metadata"):
            audit.inspect(store, filename, digest, True)
        return
    assert audit.inspect(store, filename, digest, True)["Name"] == "demo"
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="digest"):
        audit.inspect(store, filename, digest, True)


@pytest.mark.parametrize("role,owner,version,target,locked,requested", [
    ("bench-robodojo", "isaacsim-kernel", "5.1.0.0", "fastapi", "0.121.3", "==0.115.7"),
    ("policy-pi05-robodojo", "lerobot", "0.4.4", "rerun-sdk", "0.22.1", "<0.27.0,>=0.24.0"),
])
def test_matching_runtime_exception_explains_but_does_not_clear_a_conflict(
        role, owner, version, target, locked, requested):
    _, _, pins, wheels, *_ = audit.candidates(role, Path.read_bytes)
    name = owner.replace("-", "_") + "-" + version + "-py3-none-any.whl"
    store = SimpleNamespace(wheels={name: wheels[owner]})
    info = Message()
    info["Requires-Dist"] = target + requested

    def inspect(store, filename, *args):
        return info if filename == name else False

    def status(report):
        return report["profile_review"]["exceptions"][0]["status"]

    assert status(audit.check(store, role, inspect_object=inspect)) == "issuer-unverified"
    checked = audit.check(store, role, verify=True, inspect_object=inspect)
    assert status(checked) == "recorded-conflict"
    assert checked["base_dependency_conflicts"] == [[owner, target, requested, locked]]
    assert not checked["built"]
    for package in (owner, target):
        review = audit.profile_evidence(role, Path.read_bytes, {**pins, package: "9.9.9"},
                                        {}, checked["base_dependency_conflicts"])
        assert status(review) == "profile-pin-mismatch"
    for changed in (target + requested + '; python_version >= "3.11"', target + "<0.0.1",
                    target + "[extra]" + requested):
        info.replace_header("Requires-Dist", changed)
        report = audit.check(store, role, verify=True, inspect_object=inspect)
        assert status(report) == "declaration-differs" and report["base_dependency_conflicts"]
    info["Requires-Dist"] = target + requested
    assert status(audit.check(store, role, verify=True, inspect_object=inspect)) == "declaration-differs"


def test_dependency_checks_use_target_markers_and_report_actual_versions():
    info = Message()
    info["Requires-Python"] = ">=3.11.16"
    info["Requires-Dist"] = 'rerun_sdk>=0.24.0,<0.27.0; python_version=="3.11"'
    info["Requires-Dist"] = 'cpu; extra=="training"'
    info["Requires-Dist"] = 'native; sys_platform=="win32"'
    info["Requires-Dist"] = 'missing; platform_machine=="x86_64"'
    result = list(audit.base_conflicts("lerobot", info, {"rerun-sdk": "0.22.1"}, audit.target_environment("3.11")))
    assert result == [["lerobot", "rerun-sdk", "<0.27.0,>=0.24.0", "0.22.1"], ["lerobot", "missing", "", None]]
    result = list(audit.base_conflicts("demo", info, {"missing": "1.0"}, audit.target_environment("3.10")))
    assert result == [["demo", "python", ">=3.11.16", "3.10.12"]]


def test_extras_must_be_declared_and_transitive_extras_request_matching_targets():
    meta = Message()
    meta["Provides-Extra"] = "cuda_support"
    meta["Requires-Dist"] = 'runtime[gpu_libs]; extra == "cuda-support"'
    meta["Requires-Dist"] = 'disabled; extra == "cuda-support" and sys_platform == "win32"'
    versions = {"model": "1", "runtime": "2"}
    active = {"model": ["cuda-support", "other"], "runtime": ["gpu-libs"]}
    env = audit.target_environment("3.11")
    assert list(audit.base_conflicts("model", meta, versions, env, extras=active)) == [
        ["model", "model", "undeclared-extra", "other"]
    ]
    assert env["extra"] == ""
    assert not list(audit.base_conflicts("model", meta, versions, env))


@pytest.mark.parametrize("fault", ["none", "inactive", "missing", "undeclared", "version", "unknown"])
def test_selected_wheel_extras_follow_target_markers_cycles_and_unverified_providers(fault):
    role = "bench-robocasa"
    _, _, versions, pins, _, _ = audit.candidates(role, Path.read_bytes)
    meta = {name: Message() for name in ("etils", "mujoco", "numpy")}
    for name, info in meta.items():
        info["Name"] = name
        info["Version"] = versions[name]
    meta["mujoco"]["Requires-Dist"] = 'etils[e_path]; python_version == "3.11"'
    meta["etils"]["Provides-Extra"] = "e-path"
    meta["etils"]["Requires-Dist"] = 'etils[epy]; extra == "e-path"'
    meta["etils"]["Provides-Extra"] = "epy"
    meta["etils"]["Requires-Dist"] = 'numpy[records]; extra == "epy"'
    meta["numpy"]["Requires-Dist"] = 'etils[e-path]; extra == "records"'
    meta["numpy"]["Requires-Dist"] = 'other; extra == "records" and sys_platform == "win32"'
    meta["etils"]["Requires-Dist"] = 'unrequested[feature]; extra == "full"'
    if fault != "undeclared":
        meta["numpy"]["Provides-Extra"] = "records"
    if fault == "inactive":
        del meta["mujoco"]["Requires-Dist"]
    if fault == "missing":
        meta["numpy"]["Requires-Dist"] = 'missing; extra == "records"'
    if fault == "version":
        meta["numpy"]["Requires-Dist"] = 'six<1; extra == "records"'
    if fault == "unknown":
        del meta["numpy"]
    selected = {f"{name}-{versions[name]}-py3-none-any.whl": pins[name] for name in meta}
    store = SimpleNamespace(wheels=selected)
    seen = []

    def inspect(store, filename, pin, verify):
        seen.append(pin)
        return meta[filename.split("-")[0]] if verify else True

    result = audit.check(store, role, verify=True, inspect_object=inspect)
    assert not result["base_dependency_conflicts"]
    assert sorted(seen) == sorted(selected.values())
    active = {"etils": ["e-path", "epy"], "numpy": ["records"]}
    assert result["selected_extras"] == ({} if fault == "inactive" else active)
    assert result["unverified_extras"] == ({"numpy": ["records"]} if fault == "unknown" else {})
    assert result["extra_dependency_conflicts"] == {
        "missing": [["numpy", "missing", "", None]],
        "version": [["numpy", "six", "<1", versions["six"]]],
        "undeclared": [["numpy", "numpy", "undeclared-extra", "records"]],
    }.get(fault, [])
    review = audit.check(store, role, inspect_object=inspect)
    assert all(review[key] is None for key in ("selected_extras", "unverified_extras", "extra_dependency_conflicts"))


def test_octo_explicit_cuda_extra_survives_flattened_lock_and_checks_only_active_edges():
    role = "policy-octo"
    _, _, versions, pins, _, _ = audit.candidates(role, Path.read_bytes)
    store = SimpleNamespace(wheels={}, sdists={})
    missing = audit.check(store, role, verify=True)
    assert missing["requested_extras"] == missing["unverified_extras"] == {"jax": ["cuda12-pip"]}
    store.wheels["jax-" + versions["jax"] + "-py3-none-any.whl"] = pins["jax"]
    info = Message()
    info["Name"] = "jax"
    info["Version"] = versions["jax"]
    info["Provides-Extra"] = "cuda12_pip"
    info["Requires-Dist"] = 'jaxlib==0.4.20+cuda12.cudnn89; extra == "cuda12_pip"'
    info["Requires-Dist"] = 'nvidia-cudnn-cu12>=9; extra == "cuda12-pip"'
    info["Requires-Dist"] = 'tpu-only; extra == "tpu"'

    def inspect(store, filename, digest, verify, size=None):
        return info if digest == pins["jax"] else None

    result = audit.check(store, role, verify=True, inspect_object=inspect)
    assert result["selected_extras"] == {"jax": ["cuda12-pip"]} and not result["unverified_extras"]
    assert not result["base_dependency_conflicts"]
    assert result["extra_dependency_conflicts"] == [
        ["jax", "nvidia-cudnn-cu12", ">=9", versions["nvidia-cudnn-cu12"]]]
    assert not result["unresolved"] and result["missing_sha256"]["jaxlib"] == pins["jaxlib"]


@pytest.mark.parametrize("role", ["policy-octo", "bench-robodojo"])
@pytest.mark.parametrize("fault", ["sha256", "url", "index", "bytes", "name", "sha256_basis", "duplicate"])
def test_special_origins_bind_exact_official_issuer_and_worker_pin(role, fault):
    _, lock = audit.updates.WHEEL_INPUTS[role]
    path = audit.build.ROOT / lock

    def change(current):
        if path != current:
            return current.read_bytes()
        data = json.loads(current.read_bytes())
        item, = data["origin_wheels"]
        if fault == "duplicate":
            data["origin_wheels"].append(item)
        else:
            item[fault] = "invalid"
        return json.dumps(data).encode()

    with pytest.raises(ValueError, match="official wheel"):
        audit.candidates(role, change)


@pytest.mark.parametrize("change", [
    "jax==0.4.20", "jax[cuda11_pip]==0.4.20", "jax[cuda12_pip]==0.4.21",
    "jax[cuda12_pip]>=0.4.20", 'jax[cuda12_pip]==0.4.20; python_version == "3.10"',
    "jax[cuda12_pip]==0.4.20\njax==0.4.20", "jax[cuda12_pip]==0.4.20\nscipy==0.1",
    "jax[cuda12_pip]==0.4.20\nundeclared-input==1",
])
def test_octo_rejects_unlocked_roots_or_dropped_gpu_extra(change):
    def read(path):
        if path.name == "requirements.in":
            return change.encode()
        return path.read_bytes()

    with pytest.raises(ValueError, match="Octo"):
        audit.check(SimpleNamespace(wheels={}, sdists={}), "policy-octo", read=read)
