"""The evaluation environment needs both input files and separately pinned source products."""

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.dev import check_libero_materials as audit, prepare_mimicgen_sdists as builds


def inventory():
    spec = json.loads(audit.LOCK.read_bytes())
    wheels, archives = {}, {}
    for row in [*spec["packages"], spec["build_cmake"]]:
        (archives if row["filename"].endswith(".gz") else wheels)[row["filename"]] = row["sha256"]
    shared = builds.registered("libero-replay")
    for product in shared["sdists"]:
        wheels[product["wheel"]] = product["wheel_sha256"]
    for filename, pin in builds.backend_pins(shared, builds.BACKEND_LOCK.read_bytes()).values():
        wheels[filename] = pin
    return SimpleNamespace(wheels=wheels, sdists=archives, checksum="d" * 64,
                           blob=lambda _: pytest.fail("index review read package bytes"))


def test_raw_pins_cover_both_files_without_converting_source_hashes_to_wheel_hashes():
    result = audit.check(inventory())
    assert result["role"] == "bench-libero"
    assert len(result["wheels"]) == 96 and result["source_packages"] == 7
    assert result["packages"] == 99 and result["raw_bytes"] == 671008022
    assert result["missing"] == []
    assert result["unlocked_products"] == ["antlr4-python3-runtime", "egl-probe", "robomimic"]
    assert not result["payloads_checked"] and not result["built"]
    assert "setuptools==75.3.0" in result["wheels"]
    assert result["build_inputs"]["setuptools"].startswith("setuptools-80.9.0-")
    assert "cmake==4.0.2" not in result["wheels"]


@pytest.mark.parametrize("bad", [
    "wrong-version", "omitted", "duplicate", "aliased", "url", "sha", "abi", "wrong-source", "revision", "cmake",
])
def test_ambiguous_or_stale_inputs_cannot_become_compilation_requests(bad):
    lock = json.loads(audit.LOCK.read_bytes())
    packages = lock["packages"]
    first = packages[0]
    if bad == "wrong-version":
        first["version"] = "0.0.0"
    elif bad == "omitted":
        packages.pop()
    elif bad == "duplicate":
        packages.append(first)
    elif bad == "aliased":
        first["url"] += "?untrusted"
    elif bad == "url":
        first["url"] = first["url"].replace("pythonhosted.org", "example.invalid")
    elif bad == "sha":
        first["sha256"] = "g" * 64
    elif bad == "abi":
        for key in ("filename", "url"):
            first[key] = first[key].replace("py3-none-any", "cp311-cp311-win_amd64")
    elif bad == "wrong-source":
        next(row for row in packages if row["name"] == "gym")["sha256"] = "0" * 64
    elif bad == "cmake":
        lock["build_cmake"] = first
    else:
        lock["source_revision"] = "0" * 40
    with pytest.raises(ValueError):
        audit.check(inventory(), read=lambda path: json.dumps(lock).encode() if path == audit.LOCK else path.read_bytes())


def test_missing_and_altered_pins_do_not_silently_switch_versions():
    store = inventory()
    raw = next(iter(store.sdists))
    del store.sdists[raw]
    selected = next(iter(store.wheels))
    del store.wheels[selected]
    assert audit.check(store)["missing"] == sorted([raw, selected])
    store.wheels[selected] = "a" * 64
    with pytest.raises(ValueError, match="digest"):
        audit.check(store)


def test_pinned_source_payload_checked_without_unpacking_or_executing(tmp_path):
    archive = tmp_path / "package.tar.gz"
    archive.write_bytes(b"source bytes")
    digest = sha256(archive.read_bytes()).hexdigest()
    store = SimpleNamespace(wheels={}, sdists={archive.name: digest}, blob=lambda _: archive)
    assert audit.available(store, archive.name, digest, True, archive.stat().st_size)
    with pytest.raises(ValueError, match="size"):
        audit.available(store, archive.name, digest, True, 1)
    archive.write_bytes(b"forged bytes")
    with pytest.raises(ValueError, match="digest"):
        audit.available(store, archive.name, digest, True)


def test_requirements_conflict_between_core_and_reference_is_not_hidden():
    def read(path: Path):
        raw = path.read_bytes()
        return raw + b"\nnumpy==0.0.1\n" if path.name == "reference-requirements.txt" else raw

    with pytest.raises(ValueError, match="inconsistent"):
        audit.check(inventory(), read=read)
