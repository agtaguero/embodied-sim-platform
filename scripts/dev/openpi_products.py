"""Bind three locally built OpenPI wheels to the upstream source and tool locks."""

from hashlib import sha256
import json
import re

from packaging.utils import canonicalize_name, parse_wheel_filename

from . import check_openpi_materials as check, ingest_candidate_wheels as intake


LOCK = check.updates.SPECS + "policy-pi05/openpi-products.lock.json"
NAMES = {"antlr4-python3-runtime", "evdev", "lerobot"}
FORK_CONFLICTS = {
    "openpi": {"lerobot": {"installed_reference": "0.1.0", "requested": "==0.3.3"}},
    "openpi-client": {"tree": {"installed_reference": None, "requested": ">=0.2.4"}},
}


def select(inputs, role):
    if role not in (check.BASE_ROLE, check.FORK_ROLE):
        raise ValueError("Unknown OpenPI candidate")
    fork = role == check.FORK_ROLE
    key = "robocasa_reference" if fork else "base"
    candidate = inputs["candidates"][key]
    packages = 206 if fork else 203
    if (role not in inputs["roles"] or inputs["verified_indexed_payloads"] is not True
            or inputs["source"]["projection"]["checked"] is not True
            or inputs["lerobot"]["source_verified"] is not True or key not in inputs["lerobot"]["candidates"]
            or inputs["missing"] or candidate["missing"] or candidate["metadata_conflicts"]
            or not candidate["wheel_metadata_checked"] == candidate["wheel_count"] == packages - 5
            or candidate["package_count"] != packages or candidate["unlocked_products"] != sorted(NAMES)
            or candidate["declaration_conflicts"] != (FORK_CONFLICTS if fork else {"openpi": {}, "openpi-client": {}})):
        raise ValueError("Incomplete OpenPI reference closure or unexpected declaration conflict")
    if fork and inputs["robocasa"]["declaration_basis"] != key:
        raise ValueError("Only the deployed RoboCasa inference dependency selection is supported")
    return key, candidate


def pins(raw, inputs, tools):
    data = json.loads(raw)
    rows = data["wheels"]
    if (data["schema"] != "sim-platform-openpi-products.v1" or rows.keys() != NAMES
            or data["input_lock_sha256"] != inputs["lock_sha256"]
            or data["tool_lock_sha256"] != tools["lock_sha256"]):
        raise ValueError("OpenPI products are for a different input closure")
    for name, row in rows.items():
        filename = row["filename"]
        parsed, version, _, tags = parse_wheel_filename(filename)
        source = inputs["lerobot"] if name == "lerobot" else inputs["distributions"][name]
        digest = source["content_sha256" if name == "lerobot" else "sha256"]
        if (parsed != name or str(version) != source["version"] or not check.target_tags("3.11").intersection(tags)
                or not re.fullmatch("[A-Za-z0-9_.+-]+", filename) or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
                or row["source_sha256"] != digest or type(row["bytes"]) is not int or not 0 < row["bytes"] <= 4 * 1024**2
                or (name != "evdev" and not filename.endswith("-py3-none-any.whl"))):
            raise ValueError("Wrong OpenPI product identity or source: " + name)
    return rows


def stage(directory, destination, rows, inputs, candidate):
    """Copy just three named files into private staging and inspect the bytes that will be installed."""
    if not directory.is_dir() or directory.resolve() != directory:
        raise ValueError("Require an ordinary, absolute OpenPI products directory")
    destination.mkdir(mode=0o700)
    versions = {k: v["version"] for k, v in inputs["distributions"].items()}
    versions["lerobot"] = inputs["lerobot"]["version"]
    versions.update({k: v["version"] for k, v in inputs["source"]["projects"].items()})
    extras = {name: candidate["selected_extras"].get(name, []) for name in versions}
    lines = candidate["wheel_requirements"].copy()
    if (sha256(("\n".join(lines) + "\n").encode()).hexdigest() != candidate["wheel_requirements_sha256"]
            or any(canonicalize_name(line.split("==")[0].partition("[")[0]) in NAMES for line in lines)):
        raise ValueError("OpenPI runtime wheel pins changed before product staging")
    for name, row in sorted(rows.items()):
        filename, digest = row["filename"], row["sha256"]
        source, path = directory / filename, destination / filename
        if (source.stat().st_size != row["bytes"] or check.build.stage_local_wheel(source, path, {digest}) != digest):
            raise ValueError("OpenPI product digest or size mismatch: " + name)
        intake.verify_records(path, filename)
        intake.materials.wheel_tags(filename, path)
        metadata = check.wheels.wheel_metadata(filename, path)
        if list(check.wheels.base_conflicts(name, metadata, versions, check.ENV, extras=extras)):
            raise ValueError("Unexpected OpenPI product dependency: " + name)
        lines.append(f"{name}=={versions[name]} --hash=sha256:{digest}")
    raw = ("\n".join(sorted(lines)) + "\n").encode()
    if len(check.build.locked_wheel_requirements(raw)) != candidate["package_count"] - 2:
        raise ValueError("Incomplete OpenPI runtime")
    return raw


def backend(store, tools, destination):
    """Keep six editable-build requirements separate from both runtime inventories."""
    if (tools["missing_target_wheels"] or tools["metadata_conflicts"]
            or not tools["dependencies_checked"] or not tools["wheel_requires_python_checked"]):
        raise ValueError("Incomplete OpenPI build toolchain")
    destination.mkdir()
    lines, wheels = [], {}
    for filename, digest in sorted(tools["tag_matched_wheels"].items()):
        name = parse_wheel_filename(filename)[0]
        if name != "poetry-core":
            lines.append(f'{name}=={tools["versions"][name]} --hash=sha256:{digest}')
            wheels[filename] = digest
    raw = ("\n".join(lines) + "\n").encode()
    selected = check.build.stage_wheels(None, check.build.locked_wheel_requirements(raw), destination,
                                        linux_python="3.11", store=store)
    if len(selected) != 6 or selected != wheels:
        raise ValueError("Staged editable build wheels differ from the tool lock")
    (destination / "requirements.txt").write_bytes(raw)
    return {"lock_sha256": sha256(raw).hexdigest(), "wheels": wheels}
