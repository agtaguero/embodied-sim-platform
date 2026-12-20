"""Check raw wheel/source candidates for the remaining runtimes, with no installation or build."""

import argparse
from email.parser import BytesHeaderParser
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from zipfile import BadZipFile, ZipFile

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename
from packaging.version import Version

if __package__:
    from . import build_capability_image as build, plan_image_updates as updates
    from .image_materials import MaterialCatalog
    from .ingest_image_materials import available
    from .material_targets import target_environment, target_tags
else:
    import build_capability_image as build
    import plan_image_updates as updates
    from image_materials import MaterialCatalog
    from ingest_image_materials import available
    from material_targets import target_environment, target_tags


# Only the installed distribution list is exhaustive for OFT. Its local editable entry is
# excluded, never interpreted as a path. RoboCasa has direct pins only, across two files.
INVENTORIES = {
    "bench-robocasa": ("3.11", ("requirements.txt", "reference-requirements.txt")),
    "bench-robodojo": ("3.11", ("packages.lock",)),
    "bench-robotwin": ("3.11", ("requirements.lock",)),
    "policy-octo": ("3.10", ("requirements.lock",)),
    "policy-openvla-oft": ("3.10", ("installed-packages.txt", "requirements.txt")),
    "policy-pi05-robodojo": ("3.11", ("packages.lock",)),
}
INDEX_LINES = {
    "bench-robocasa": "--extra-index-url https://download.pytorch.org/whl/cpu",
    "policy-octo": "--find-links https://storage.googleapis.com/jax-releases/jax_cuda_releases.html",
}


def versions(role, raw):
    result = {}
    editable = False
    for line in raw.decode().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line == INDEX_LINES.get(role):
            continue
        if (role == "policy-openvla-oft" and not editable and line.startswith("-e file:///")
                and line.endswith("/oft-transformers-source")):
            editable = True
            continue
        if not re.fullmatch(r"[\w.-]+==[\w.+!-]+", line):
            raise ValueError("Expected a pinned distribution in " + role)
        name, version = line.split("==")
        key = canonicalize_name(name)
        if key in result:
            raise ValueError("Duplicate dependency " + key)
        result[key] = version
    if not result:
        raise ValueError("Empty package inventory")
    return result


def source_rows(role, raw):
    data = json.loads(raw)
    if data["role"] != role or data["schema"] != "sim-platform-source-candidates.v1":
        raise ValueError("Wrong source candidate role or format")
    archives = {}
    for row in data["sdists"]:
        name, version = parse_sdist_filename(row["filename"])
        if (name != row["name"] or str(version) != row["version"] or name in archives
                or not row["filename"].endswith(".tar.gz") or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
                or type(row["bytes"]) is not int or row["bytes"] <= 0
                or not re.fullmatch(r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/"
                                    r"[a-f0-9]{60}/[A-Za-z0-9_.+-]+", row["source"])
                or row["source"].rsplit("/", 1)[1] != row["filename"]):
            raise ValueError("Invalid or ambiguous source candidate " + name)
        archives[name] = row
    unresolved = {}
    for row in data["unresolved"]:
        name = row["name"]
        if (name != canonicalize_name(name) or name in unresolved
                or row["reason"] not in {"missing-digest", "origin-conflict"}):
            raise ValueError("Invalid unresolved distribution")
        unresolved[name] = row
    return archives, unresolved


def candidates(role, read):
    python, names = INVENTORIES[role]
    lock, *extra = (build.ROOT / path for path in updates.WHEEL_INPUTS[role])
    raw = read(lock)
    rows = build.locked_wheel_requirements(raw)
    packages = {}
    wheels = {}
    for line in rows:
        spec, *pins = line.split()
        name, version = spec.split("==")
        if (name != canonicalize_name(name) or name in packages or "[" in name or len(pins) != 1):
            raise ValueError("Expected one canonical package and wheel digest per row")
        packages[name] = version
        wheels[name] = pins[0].removeprefix("--hash=sha256:")
    if len(set(wheels.values())) != len(wheels):
        raise ValueError("One wheel digest cannot identify different packages")
    archives, unresolved = source_rows(role, read(extra[0])) if extra else ({}, {})
    for row in [*archives.values(), *unresolved.values()]:
        name = row["name"]
        if name in packages:
            raise ValueError("Multiple material kinds for " + name)
        packages[name] = row["version"]
    if len({*wheels.values(), *(r["sha256"] for r in archives.values())}) != len(wheels) + len(archives):
        raise ValueError("Conflicting source identities")
    for index, path in enumerate(names):
        expected = versions(role, read(lock.parent.parent / path))
        if ((index == 0 and role != "bench-robocasa" and expected != packages)
                or not expected.items() <= packages.items()):
            raise ValueError("Material versions differ from " + path)
    return python, sha256(raw).hexdigest(), packages, wheels, archives, unresolved


def inspect(store, filename, pin, verify, size=None):
    """Inspect a given object once per CLI call. Never import wheel contents."""
    if not available(store, filename, pin, verify, size):
        return False
    if not verify or not filename.endswith(".whl"):
        return True
    with ZipFile(store.blob(pin)) as archive:
        entries = [r for r in archive.infolist()
                   if r.filename.count("/") == 1 and r.filename.endswith(".dist-info/METADATA")]
        if len(entries) != 1 or not 0 < entries[0].file_size <= 4 * 1024**2:
            raise ValueError("Missing, duplicate or oversized wheel metadata")
        info = BytesHeaderParser().parsebytes(archive.read(entries[0]))
    name, version, _, _ = parse_wheel_filename(filename)
    if (len(info.get_all("Name", [])) != 1 or len(info.get_all("Version", [])) != 1
            or canonicalize_name(info["Name"]) != name or Version(info["Version"]) != version
            or len(info.get_all("Requires-Python", [])) > 1):
        raise ValueError("Wheel metadata differs from " + filename)
    return info


def base_conflicts(name, info, versions, env):
    """Only unconditional or target-specific dependencies. Extras and editable sources need a separate audit."""
    requires = info.get("Requires-Python")
    if requires and not SpecifierSet(requires).contains(env["python_full_version"]):
        yield [name, "python", requires, env["python_full_version"]]
    for raw in info.get_all("Requires-Dist", []):
        req = Requirement(raw)
        if req.marker and not req.marker.evaluate(env):
            continue
        target = canonicalize_name(req.name)
        observed = versions.get(target)
        if req.url or not observed or not req.specifier.contains(observed, prereleases=True):
            yield [name, target, "direct-reference" if req.url else str(req.specifier), observed]


def check(store, role, *, read=Path.read_bytes, verify=False, inspect_object=inspect):
    python, checksum, versions, wheels, archives, unresolved = candidates(role, read)
    env = target_environment(python)
    conflicts = []
    by_digest = {}
    for filename, pin in store.wheels.items():
        if pin in by_digest and pin in wheels.values():
            raise ValueError("Ambiguous catalog wheel identity")
        by_digest[pin] = filename
    missing = {}
    found = {}
    for name, pin in wheels.items():
        filename = by_digest.get(pin)
        if filename is None:
            missing[name] = pin
            continue
        distribution, version, _, tags = parse_wheel_filename(filename)
        if distribution != name or str(version) != versions[name] or not tags & target_tags(python):
            raise ValueError("Wrong wheel identity or target for " + name)
        info = inspect_object(store, filename, pin, verify)
        if not info:
            raise ValueError("Missing indexed wheel " + name)
        found[name] = filename
        if verify:
            conflicts.extend(base_conflicts(name, info, versions, env))
    for name, row in archives.items():
        if inspect_object(store, row["filename"], row["sha256"], verify, row["bytes"]):
            found[name] = row["filename"]
        else:
            missing[name] = row["sha256"]
    return {
        "role": role, "target": "linux/amd64", "python": python, "wheel_lock_sha256": checksum,
        "packages": len(versions), "wheel_pins": len(wheels), "unresolved": unresolved,
        "source_products_unlocked": sorted(archives), "present": found, "missing_sha256": missing,
        "base_dependency_conflicts": conflicts if verify else None,
        "present_payloads_checked": verify, "source_checkouts_checked": False, "built": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--role", choices=sorted(INVENTORIES), action="append")
    parser.add_argument("--verify-payloads", action="store_true")
    args = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, args.commit)
        store = MaterialCatalog(args.material_catalog, args.catalog_sha256, None)

        def read(path):
            return updates.git(build.ROOT, "cat-file", "blob", commit + ":" + path.relative_to(build.ROOT).as_posix())

        inspect_once = lru_cache(maxsize=None)(inspect)
        reports = {role: check(store, role, read=read, verify=args.verify_payloads, inspect_object=inspect_once)
                   for role in sorted(set(args.role or INVENTORIES))}
        missing = {digest for r in reports.values() for digest in r["missing_sha256"].values()}
        result = {"source_commit": commit, "catalog_sha256": store.checksum, "roles": reports,
                  "distinct_missing_raw": len(missing)}
    except (ValueError, KeyError, OSError, TypeError, AttributeError, subprocess.CalledProcessError, BadZipFile) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(bool(missing) or any(r["unresolved"] or r["source_products_unlocked"] or r["base_dependency_conflicts"]
                                    for r in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
