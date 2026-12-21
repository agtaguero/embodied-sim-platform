"""Verify the offline OpenPI policy inputs using only the standard library."""

from hashlib import sha256
import json
import re


BASE = "policy-pi05"
FORK = "policy-pi05-robocasa"
ROLES = {BASE: "policy-openpi", FORK: "policy-openpi-robocasa"}
SPEC = "config/runtime-specs/policy-pi05/"
# Packaging files are selected at the pinned revision in addition to the runtime inventory.
BASE_BUILD_FILES = {
    "packages/openpi-client/pyproject.toml": "cacd55394787338bef9d6e7c2e4ecaefd0bc90b3362ac48fe20d9a7f201147d6",
    "README.md": "567fc57766bd736664f50126cab8145af4071ca16cc5e238f2b11e369169c3b5",
    "LICENSE": "43070e2d4e532684de521b885f385d0841030efa2b1a20bafb76133a5e1379c1",
}
FORK_CONFLICTS = {
    "openpi": {"lerobot": {"installed_reference": "0.1.0", "requested": "==0.3.3"}},
    "openpi-client": {"tree": {"installed_reference": None, "requested": ">=0.2.4"}},
}


def backend(spec, read, raw):
    """The OpenPI and XPolicyLab workers both install their two projects with Hatchling."""
    runtime, = spec["runtimes"]
    pin = spec["backend_wheels"]
    tools = json.loads(read(SPEC + "image-build-tools.lock.json"))
    digest = sha256(raw).hexdigest()
    if (set(pin) != {"lock", "lock_sha256"} or pin["lock_sha256"] != digest
            or tools["schema"] != "sim-platform-openpi-build-tools.v1"
            or tools["python_version"].rsplit(".", 1)[0] != runtime["version"]):
        raise ValueError("Editable backend lock or target interpreter differs from the toolchain")
    lines, expected = [], {}
    names = {"editables", "hatchling", "packaging", "pathspec", "pluggy", "trove_classifiers", "poetry_core"}
    for row in sorted(tools["wheels"], key=lambda item: item["filename"]):
        filename, checksum = row["filename"], row["sha256"]
        match = re.fullmatch(r"([a-z_]+)-([0-9.]+)-py3-none-any\.whl", filename)
        if not match or match[1] not in names or not re.fullmatch("[a-f0-9]{64}", checksum):
            raise ValueError("Unexpected or duplicate editable backend wheel")
        names.remove(match[1])
        # Poetry builds the LeRobot product separately. Never expose it to the editable hooks.
        if match[1] != "poetry_core":
            lines.append(f"{match[1].replace('_', '-')}=={match[2]} --hash=sha256:{checksum}")
            expected[filename] = checksum
    if names or raw != ("\n".join(lines) + "\n").encode():
        raise ValueError("Expected the complete six-wheel Hatchling backend lock")
    return {"lock_sha256": digest, "wheels": expected}


def policy_inputs(spec, native, read, *, sources=None):
    """Bind the ordinary staging and publication receipts to the audited inference selection."""
    runtime, = spec["runtimes"]
    worker, = native["runtimes"]
    name = runtime["name"]
    fork = name == FORK
    raw = read(SPEC + "image-inputs.lock.json")
    original = json.loads(raw)
    products = json.loads(read(SPEC + "openpi-products.lock.json"))
    source = json.loads(read(SPEC + "source.json"))
    files = {**source["files_sha256"], **BASE_BUILD_FILES}
    projects = [
        {"directory": "openpi-source/packages/openpi-client", "checkout": "openpi-source",
         "distribution": "openpi-client", "version": "0.1.0"},
        {"directory": "openpi-source", "distribution": "openpi", "version": "0.1.0"},
    ]
    selection = [{"family": BASE, "name": "openpi-source", "checkout": "openpi-source", "paths": sorted(files)}]
    if (name not in ROLES or runtime["version"] != "3.11" or runtime.get("editable_sources") != projects
            or runtime.get("resolve_after_editables") is not True or spec["sources"] != selection
            or source["revision"] != original["openpi"] or fork != ("openpi_fork" in spec)
            or "backend_wheels" not in spec or products["schema"] != "sim-platform-openpi-products.v1"
            or products["input_lock_sha256"] != sha256(raw).hexdigest()
            or products["tool_lock_sha256"] != sha256(read(SPEC + "image-build-tools.lock.json")).hexdigest()
            or runtime["lock_sha256"] != products["runtime_lock_sha256"][name]):
        raise ValueError("OpenPI recipe differs from the reviewed policy inputs")
    wheels = {k: v for k, v in original["shared"].items() if k.endswith(".whl")}
    wheels.update({row["filename"]: row["sha256"] for row in products["wheels"].values()})
    if fork:
        wheels.update(original["robocasa_extra"])
    if len(wheels) != (204 if fork else 201) or worker["staged_wheels"] != wheels:
        raise ValueError("OpenPI installed wheel selection or product identity changed")
    if sources is not None:
        for path, digest in files.items():
            if sha256((sources / "openpi-source" / path).read_bytes()).hexdigest() != digest:
                raise ValueError("Wrong OpenPI source or packaging file: " + path)
    return FORK_CONFLICTS if fork else {"openpi": {}, "openpi-client": {}}
