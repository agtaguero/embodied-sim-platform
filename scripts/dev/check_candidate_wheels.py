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


def versions(role, raw, *, expect_editable=False):
    result = {}
    editable = False
    for line in raw.decode().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line == INDEX_LINES.get(role):
            continue
        if (expect_editable and not editable
                and re.fullmatch(r"-e file:///(?:[^/\s?#]+/)*oft-transformers-source", line)):
            editable = True
            continue
        if not re.fullmatch(r"[\w.-]+==[\w.+!-]+", line):
            raise ValueError("Expected a pinned distribution in " + role)
        name, version = line.split("==")
        key = canonicalize_name(name)
        if key in result:
            raise ValueError("Duplicate dependency " + key)
        result[key] = version
    if not result or editable != expect_editable:
        raise ValueError("Incomplete package inventory for " + role)
    return result


def octo_extras(read, versions):
    """The compiled lock flattens extras, including the CUDA variant requested by Octo."""
    raw = read(build.ROOT / build.OCTO_REQUIREMENTS)
    roots, requested = set(), {}
    for line in raw.decode().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line == INDEX_LINES["policy-octo"]:
            continue
        req = Requirement(line)
        name = canonicalize_name(req.name)
        if (name in roots or name not in versions or req.marker or req.url
                or str(req.specifier) != "==" + versions[name]):
            raise ValueError("Octo direct requirement differs from lock for " + name)
        roots.add(name)
        if req.extras:
            requested[name] = sorted({canonicalize_name(key) for key in req.extras})
    if "cuda12-pip" not in requested.get("jax", ()):
        raise ValueError("Octo requires its JAX CUDA extra")
    return requested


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


def wheel_pins(raw):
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
    return packages, wheels


def wheel_origins(role, raw, packages, pins):
    """Bind exceptional official archives to the ordinary worker pins, including their provenance."""
    origins = {}
    for item in json.loads(raw).get("origin_wheels", []):
        filename = item["filename"]
        name, version, _, tags = parse_wheel_filename(filename)
        if (name in origins or item["name"] != name or str(version) != item["version"]
                or packages.get(name) != item["version"] or not pins.get(name) or pins[name] != item["sha256"]
                or not tags & target_tags(INVENTORIES[role][0]) or type(item["bytes"]) is not int or item["bytes"] <= 0):
            raise ValueError("Inconsistent official wheel pin")
        if role == "policy-octo" and name == "jaxlib":
            public = "https://storage.googleapis.com/jax-releases/"
            valid = (item["index"] == public + "jax_cuda_releases.html" and item["url"] == public + "cuda12/" + filename
                     and item["sha256_basis"] == "verified-local-payloads"
                     and re.fullmatch("[1-9][0-9]+", item["object_generation"])
                     and re.fullmatch("[a-zA-Z0-9+/]{6}==", item["crc32c"]))
        elif role == "bench-robodojo" and name == "triton":
            valid = (item["index"] == "https://download.pytorch.org/whl/cu128/triton/"
                     and item["url"] == "https://download-r2.pytorch.org/whl/" + filename
                     and item["sha256_basis"] == "publisher-index")
        else:
            valid = False
        if not valid:
            raise ValueError("Unrecognized official wheel origin")
        origins[name] = item
    return origins


def candidates(role, read):
    python, names = INVENTORIES[role]
    lock, *extra = (build.ROOT / path for path in updates.WHEEL_INPUTS[role])
    raw = read(lock)
    packages, wheels = wheel_pins(raw)
    archives, unresolved = {}, {}
    if extra:
        source = read(extra[0])
        archives, unresolved = source_rows(role, source)
        wheel_origins(role, source, packages, wheels)
    for row in [*archives.values(), *unresolved.values()]:
        name = row["name"]
        if name in packages:
            raise ValueError("Multiple material kinds for " + name)
        packages[name] = row["version"]
    if len({*wheels.values(), *(r["sha256"] for r in archives.values())}) != len(wheels) + len(archives):
        raise ValueError("Conflicting source identities")
    for index, path in enumerate(names):
        expected = versions(role, read(lock.parent.parent / path),
                            expect_editable=role == "policy-openvla-oft" and index == 0)
        if ((index == 0 and role != "bench-robocasa" and expected != packages)
                or not expected.items() <= packages.items()):
            raise ValueError("Material versions differ from " + path)
    return python, sha256(raw).hexdigest(), packages, wheels, archives, unresolved


def oft_editable(read, checksum, versions):
    """Check the proposed provider declaration, never the historical editable path or an installed checkout."""
    directory = build.ROOT / updates.SPECS / "policy-oft"
    recipe = json.loads(read(directory / "candidate-image-build.json"))
    reference = json.loads(read(directory / "runtime-validation.json"))
    runtime, = recipe["runtimes"]
    provider, = build.editable_packages(runtime)
    lock = build.ROOT / updates.WHEEL_INPUTS["policy-openvla-oft"][0]
    if (recipe["schema"] != "sim-platform-runtime-build.v1" or runtime["name"] != "policy-oft"
            or runtime["version"] != "3.10" or runtime.get("resolve_after_editables") is not True
            or runtime["lock_sha256"] != checksum or runtime["lock"] != lock.relative_to(directory).as_posix()
            or reference["versions"]["transformers"] != "4.40.1"
            or "transformers" in versions or provider != {
                "distribution": "transformers", "directory": "oft-transformers-source",
                "version": reference["versions"]["transformers"]}):
        raise ValueError("OFT editable provider differs from the reference runtime or wheel lock")
    expected = (
        ("oft-source", None, "openvla-oft", reference["source_revision"], {"prismatic"}),
        (provider["directory"], "source", "transformers-openvla-oft", reference["transformers_source_revision"],
         {"src", "setup.py", "pyproject.toml"}),
    )
    for source, (name, component, repository, revision, files) in zip(recipe["sources"], expected, strict=True):
        if (source["family"] != "policy-oft/image-inputs" or source["checkout"] != name
                or source["name"] != name or source.get("component") != component):
            raise ValueError("Unexpected OFT source provider")
        record, _ = build.native_source_record(source, lambda path: read(build.ROOT / path))
        if (record["destination"] != name or record["commit"] != revision
                or record["repository"] != f"https://github.com/moojink/{repository}.git"
                or not files.issubset(record["paths"])):
            raise ValueError("OFT checkout differs from its pinned source or installation layout")
    return {"transformers": {"version": provider["version"], "directory": provider["directory"],
                             "revision": reference["transformers_source_revision"]}}


def inspect(store, filename, pin, verify, size=None):
    """Inspect a given object once per CLI call. Never import wheel contents."""
    if not available(store, filename, pin, verify, size):
        return False
    if not verify or not filename.endswith(".whl"):
        return True
    return wheel_metadata(filename, store.blob(pin))


def wheel_metadata(filename, path):
    """Check the distribution identity without requiring a published catalog entry."""
    with ZipFile(path) as archive:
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


def base_conflicts(name, info, versions, env, *, extras=None):
    """Check the target and, when supplied, the extras selected by a pinned dependency graph."""
    contexts = [env]
    if extras is not None:
        enabled = set(extras[name])
        declared = {canonicalize_name(key) for key in info.get_all("Provides-Extra", [])}
        for extra in sorted(enabled - declared):
            yield [name, name, "undeclared-extra", extra]
        contexts.extend({**env, "extra": key} for key in sorted(enabled))
    requires = info.get("Requires-Python")
    if requires and not SpecifierSet(requires).contains(env["python_full_version"]):
        yield [name, "python", requires, env["python_full_version"]]
    for raw in info.get_all("Requires-Dist", []):
        req = Requirement(raw)
        if req.marker and not any(req.marker.evaluate(context) for context in contexts):
            continue
        target = canonicalize_name(req.name)
        observed = versions.get(target)
        if req.url or not observed or not req.specifier.contains(observed, prereleases=True):
            yield [name, target, "direct-reference" if req.url else str(req.specifier), observed]
        elif extras is not None:
            for extra in sorted({canonicalize_name(key) for key in req.extras} - set(extras[target])):
                yield [name, target, "missing-extra", extra]


PROFILES = {"bench-robodojo": "robodojo", "policy-pi05-robodojo": "policy-robodojo-pi05"}


def profile_evidence(role, read, versions, metadata, conflicts):
    """Explain a pinned compatibility exception. Keep the original conflict and all build holds."""
    if role not in PROFILES:
        return {}
    raw = read(build.ROOT / "config/runtime-specs/dependency-profiles.json")
    spec = json.loads(raw)
    if spec["schema_version"] != "runtime-dependency-profiles.v1":
        raise ValueError("Unknown runtime dependency profile format")
    profile = spec["profiles"][PROFILES[role]]
    expected = {}
    for req in map(Requirement, profile["require"]):
        key = canonicalize_name(req.name)
        if key in expected or req.url or req.extras or req.marker or not re.fullmatch(r"==[\w.+!-]+", str(req.specifier)):
            raise ValueError("Expected exact independent runtime profile pins")
        expected[key] = str(req.specifier)[2:]
    observations = []
    for issuer, rules in profile["upstream_compatibility_exceptions"].items():
        owner = canonicalize_name(issuer)
        for rule in map(Requirement, rules):
            target = canonicalize_name(rule.name)
            selected = versions.get(target)
            if (not {owner, target} <= expected.keys() or versions.get(owner) != expected[owner]
                    or selected != expected[target]):
                status = "profile-pin-mismatch"
            elif owner not in metadata:
                status = "issuer-unverified"
            else:
                declared = map(Requirement, metadata[owner].get_all("Requires-Dist", []))
                relevant = [str(req) for req in declared if canonicalize_name(req.name) == target]
                row = [owner, target, str(rule.specifier), selected]
                matches = relevant == [str(rule)] and row in conflicts
                status = "recorded-conflict" if matches else "declaration-differs"
            observations.append({"package": owner, "version": versions.get(owner), "requirement": str(rule),
                                 "selected": selected, "status": status})
    return {"profile_review": {"profile": PROFILES[role], "sha256": sha256(raw).hexdigest(),
                               "exceptions": observations}}


def selected_extras(metadata, env, requested=None):
    """Follow active Requires-Dist edges once per (distribution, extra), even for self references."""
    active = {name: set() for name in metadata}
    pending = [(name, "") for name in metadata]
    for name, extras in (requested or {}).items():
        active.setdefault(name, set()).update(map(canonicalize_name, extras))
        pending.extend((name, key) for key in active[name])
    while pending:
        name, extra = pending.pop()
        if name not in metadata:
            continue
        for raw in metadata[name].get_all("Requires-Dist", []):
            req = Requirement(raw)
            if not req.extras or (req.marker and not req.marker.evaluate({**env, "extra": extra})):
                continue
            target = canonicalize_name(req.name)
            seen = active.setdefault(target, set())
            new = {canonicalize_name(key) for key in req.extras} - seen
            seen.update(new)
            pending.extend((target, key) for key in new)
    return {name: sorted(flags) for name, flags in sorted(active.items()) if flags}


def review_wheels(store, python, versions, wheels, *, verify, inspect_object=inspect, requested=None):
    """Read pinned wheels once. Keep optional requirements separate from unconditional conflicts."""
    env = target_environment(python)
    conflicts = []
    metadata = {}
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
            metadata[name] = info
    selected = selected_extras(metadata, env, requested) if verify else None
    unknown = optional = None
    if verify:
        unknown = {name: flags for name, flags in selected.items() if name not in metadata}
        active = {name: selected.get(name, ()) for name in versions}
        optional = [issue for name, info in metadata.items() if name in selected
                    for issue in base_conflicts(name, info, versions, env, extras=active)
                    if issue not in conflicts]
    return {
        "present": found, "missing_sha256": missing, "base_dependency_conflicts": conflicts if verify else None,
        "selected_extras": selected, "unverified_extras": unknown, "extra_dependency_conflicts": optional,
    }, metadata


def check(store, role, *, read=Path.read_bytes, verify=False, inspect_object=inspect):
    python, checksum, versions, wheels, archives, unresolved = candidates(role, read)
    editables = oft_editable(read, checksum, versions) if role == "policy-openvla-oft" else {}
    # A declared editable can satisfy a version constraint, but is never a verified wheel or a source receipt.
    providers = {**versions, **{name: item["version"] for name, item in editables.items()}}
    requested = octo_extras(read, versions) if role == "policy-octo" else None
    review, metadata = review_wheels(store, python, providers, wheels, verify=verify,
                                     inspect_object=inspect_object, requested=requested)
    found, missing = review["present"], review["missing_sha256"]
    for name, row in archives.items():
        if inspect_object(store, row["filename"], row["sha256"], verify, row["bytes"]):
            found[name] = row["filename"]
        else:
            missing[name] = row["sha256"]
    return {
        "role": role, "target": "linux/amd64", "python": python, "wheel_lock_sha256": checksum,
        "packages": len(versions), "wheel_pins": len(wheels), "unresolved": unresolved,
        "source_products_unlocked": sorted(archives), **review,
        **({"requested_extras": requested} if requested else {}),
        **profile_evidence(role, read, providers, metadata, review["base_dependency_conflicts"] or []),
        **({"unverified_editables": editables} if editables else {}),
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
    return int(bool(missing) or any(
        r["unresolved"] or r["source_products_unlocked"] or r["base_dependency_conflicts"]
        or r["extra_dependency_conflicts"] or r["unverified_extras"] for r in reports.values()
    ))


if __name__ == "__main__":
    raise SystemExit(main())
