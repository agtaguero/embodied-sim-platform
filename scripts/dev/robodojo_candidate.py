"""Prepare one held RoboDojo software image offline, without starting Kit or a policy."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
from tarfile import TarError
import tempfile
from types import SimpleNamespace
from zipfile import BadZipFile

from packaging.utils import parse_wheel_filename

from . import build_capability_image as build, build_staged_image as staged, check_candidate_wheels as wheels
from . import check_openpi_materials as openpi, ingest_image_materials as ingest, native_candidate_context as shared
from . import build_candidate_sdists as sdists, check_libero_products, libero_products, sdist_products
from . import plan_image_updates as updates, robodojo_sources as dojo
from .image_materials import MaterialCatalog
from .material_targets import target_tags


BENCH, POLICY = dojo.BENCH, dojo.POLICY
TARGETS = {BENCH: "robodojo-bench", POLICY: "robodojo-policy"}
SCHEMA = "sim-platform-robodojo-context.v1"
SPEC = updates.SPECS + "robodojo/image-inputs/candidate.json"
PRODUCTS = {role: updates.WHEEL_INPUTS[role][1].replace("-sources.", "-products.") for role in TARGETS}
PROFILES = updates.SPECS + "dependency-profiles.json"
EXCEPTIONS = {
    BENCH: ["isaacsim-kernel", "fastapi", "==0.115.7", "0.121.3"],
    POLICY: ["lerobot", "rerun-sdk", "<0.27.0,>=0.24.0", "0.22.1"],
}


def recipe(read):
    spec = json.loads(read(SPEC), object_pairs_hook=staged._unique)
    system = {"lock": "../maniskill/debian-bookworm-amd64.lock.json",
              "lock_sha256": sha256(read(shared.SYSTEM)).hexdigest()}
    if (spec["schema"] != "sim-platform-robodojo-candidate.v1"
            or build.pinned(spec["base_image"]) == build.pinned(spec["runtime_python_image"])
            or spec["system_packages"] != system
            or spec["dependency_profile_sha256"] != sha256(read(PROFILES)).hexdigest()
            or spec["sources_sha256"] != sha256(read(updates.ROBODOJO_SOURCES)).hexdigest()):
        raise ValueError("Changed RoboDojo bases, system packages, dependency profile or source contract")
    return {key: spec[key] for key in ("base_image", "runtime_python_image", "system_packages")}


def product_pins(store, role, read, archives, directory, versions):
    """Only Git-approved outputs of the two independent builds may fill sdist slots."""
    lock = json.loads(read(PRODUCTS[role]), object_pairs_hook=staged._unique)
    rows = lock["products"]
    if (lock["role"] != role or lock["schema"] != "sim-platform-robodojo-products.v1"
            or not re.fullmatch("[a-f0-9]{64}", lock["sdist_review_sha256"])
            or not rows or rows.keys() != archives.keys()
            or directory.resolve() != directory or not directory.is_dir()
            or {p.name for p in directory.iterdir()} != {v["filename"] for v in rows.values()}):
        raise ValueError("Expected only the selected RoboDojo products and their registered sources")
    backend = wheels.wheel_pins(read(sdists.BACKEND))[0]["setuptools"]
    seen = set()
    for name, item in rows.items():
        source, filename = archives[name], item["filename"]
        dist, version, _, tags = parse_wheel_filename(filename)
        path = directory / filename
        if (name != dist or str(version) != source["version"] or not tags & target_tags("3.11")
                or item["source_sha256"] != source["sha256"] or not re.fullmatch("[a-f0-9]{64}", item["sha256"])
                or path.resolve() != path or not path.is_file() or path.parent != directory
                or not 0 < path.stat().st_size == item["bytes"] <= sdist_products.WHEEL_LIMIT
                or not 0 < source["bytes"] <= sdist_products.SOURCE_LIMIT
                or store.wheels.get(filename, item["sha256"]) != item["sha256"]
                or not ingest.available(store, source["filename"], source["sha256"], True, source["bytes"])):
            raise ValueError("Unverified RoboDojo wheel or source: " + name)
        data = check_libero_products._read_wheel(path, seen)
        original = store.blob(source["sha256"]).read_bytes()
        if name == "antlr4-python3-runtime" and role == BENCH:
            profile = libero_products.source_profile(source, original)
            frozen, result = libero_products.product(data, profile, versions, backend, 1700000000)
            if frozen != data:
                raise ValueError("Expected the canonical pure Python ANTLR wheel")
        else:
            profile = sdist_products.source_profile(source, original)
            result = sdist_products.product(data, profile, "3.11", versions, backend)
        if profile["wheel"] != filename or result["sha256"] != item["sha256"]:
            raise ValueError("Product differs from reviewed RoboDojo source or digest: " + name)
    return rows


def locked_lines(versions, pins):
    if not versions or versions.keys() != pins.keys() or len(set(pins.values())) != len(pins):
        raise ValueError("Incomplete or ambiguous RoboDojo wheel closure")
    return sdists._lock(versions, pins)


def stage_backend(store, role, read, materials):
    """Use only the isolated Hatchling tools needed by XPolicyLab, never the LeRobot backend."""
    target = materials / "backend"
    target.mkdir()
    if role == BENCH:
        (target / "requirements.txt").write_bytes(b"")
        return {}
    tools = openpi.build_tool_inputs(read)
    tools.pop("poetry-core")
    versions = {name: row["version"] for name, row in tools.items()}
    pins = {name: row["sha256"] for name, row in tools.items()}
    for name, row in tools.items():
        info = wheels.inspect(store, row["filename"], row["sha256"], True, row["bytes"])
        if not info or list(wheels.base_conflicts(name, info, versions, openpi.ENV, extras=dict.fromkeys(pins, ()))):
            raise ValueError("Missing or conflicting RoboDojo backend tool: " + name)
    raw = locked_lines(versions, pins)
    selected = build.stage_wheels(None, build.locked_wheel_requirements(raw), target,
                                  linux_python="3.11", store=store)
    if selected != {row["filename"]: row["sha256"] for row in tools.values()}:
        raise ValueError("Hatchling staging differs from its tool lock")
    (target / "requirements.txt").write_bytes(raw)
    return selected


def dependency_review(role, read, directory, selected, versions, pins):
    # Staging already computed the complete digest while copying each multi-GB file.
    def inspect(_store, filename, _digest, _verify):
        path = directory / filename
        ingest.wheel_tags(filename, path)
        return wheels.wheel_metadata(filename, path)

    # The pinned XPolicyLab pyproject selects these extras outside the flattened package lock.
    requested = {"jax": ["cuda12"], "fsspec": ["gcs"]} if role == POLICY else {}
    report, metadata = wheels.review_wheels(SimpleNamespace(wheels=selected), "3.11", versions, pins,
                                           verify=True, inspect_object=inspect, requested=requested)
    conflicts = report["base_dependency_conflicts"]
    profile = wheels.profile_evidence(role, read, versions, metadata, conflicts)["profile_review"]
    if (report["missing_sha256"] or report["unverified_extras"] or report["extra_dependency_conflicts"]
            or conflicts != [EXCEPTIONS[role]] or len(profile["exceptions"]) != 1
            or profile["exceptions"][0]["status"] != "recorded-conflict"):
        raise ValueError("Changed RoboDojo compatibility diagnostics or incomplete extras")
    return dict(profile_review=profile, selected_extras=report["selected_extras"], base_dependency_conflicts=conflicts)


def review(store, read, commit, reserve, base, limit, role, products):
    if (role not in TARGETS or store.scratch is None or store.scratch.resolve() != store.scratch or reserve < 0):
        raise ValueError("Expected one RoboDojo role and a private scratch directory")

    def absolute(path):
        return read(path.relative_to(build.ROOT).as_posix())

    spec = recipe(read)
    python, _, versions, pins, archives, unresolved = wheels.candidates(role, absolute)
    if python != "3.11" or unresolved:
        raise ValueError("Resolve every RoboDojo release origin before staging")
    rows = product_pins(store, role, read, archives, products, versions)
    pins.update({k: row["sha256"] for k, row in rows.items()})
    raw = locked_lines(versions, pins)
    if sha256(raw).hexdigest() != json.loads(read(PRODUCTS[role]))["wheel_lock_sha256"]:
        raise ValueError("Changed RoboDojo distribution or product lock")
    indexed = wheels.check(store, role, read=absolute)
    if indexed["missing_sha256"]:
        raise ValueError(f"Missing {len(indexed['missing_sha256'])} registered RoboDojo inputs")
    present = {name: file for name, file in indexed["present"].items() if name not in archives}
    expected = {file: pins[name] for name, file in present.items()}
    expected.update({row["filename"]: row["sha256"] for row in rows.values()})
    sources = dojo.selection(read, role)
    records = [build.native_source_record(s, read)[0] for s in sources]
    packs = [(s["checkout"], r["commit"]) for s, r in zip(sources, records, strict=True)]
    extra = sum(row["bytes"] for row in rows.values()) + 1024**2
    extra += sum(3 * store.blob(store.packs[key][0]).stat().st_size for key in packs)
    bases = shared.archive_bases(store, spec, base, limit)
    context, platform = shared.prepare_platform(store, read, {"present": present}, commit, reserve, SPEC,
                                               source_bytes=extra)
    runtime = dict(name=wheels.PROFILES[role], python="/app/.runtimes/python/worker/bin/python3.11",
                   version=python, lock="requirements.txt", lock_sha256=sha256(raw).hexdigest(),
                   imports=["torch", "fastapi"] if role == BENCH else ["torch", "openpi", "openpi_client"])
    descriptor = dict(spec, schema="sim-platform-runtime-build.v1", sources=sources, runtimes=[runtime])
    with tempfile.TemporaryDirectory(dir=context / updates.SPECS) as tmp:
        proposal = Path(tmp) / "proposal.json"
        proposal.write_text(json.dumps(descriptor))
        (proposal.parent / runtime["lock"]).write_bytes(raw)
        image, inventory = build.native_materials(proposal, context, offline=True, store=store,
                                                  wheelhouse=products, min_free_bytes=reserve)
    target, = inventory["runtimes"]
    if (image != spec["base_image"] or target["staged_wheels"] != expected or inventory["sources"] != records
            or len(expected) != len(versions)):
        raise ValueError("Staged RoboDojo inputs differ from their reviewed origins")
    materials = context / "native-materials"
    checked = dependency_review(role, absolute, materials / "wheels", expected, versions, pins)
    checkout = dojo.verify(materials, records, read, role)
    workspace = checkout["workspace"]
    if (workspace["package_pins"] != len(versions) or any(
            p["declaration_conflicts"] or p.get("build_conflicts") for p in workspace["projects"].values())):
        raise ValueError("RoboDojo editable source requirements conflict with the selected environment")
    target["editable_sources"] = workspace["editable_sources"]
    backend = stage_backend(store, role, absolute, materials)
    inventory["robodojo"] = dict(role=role, profile=checked["profile_review"], backend=backend,
                                  packages=versions, policy_files=checkout["policy_files"])
    (materials / "inventory.json").write_text(json.dumps(inventory, sort_keys=True) + "\n")
    system = build.debian_packages(materials, None, offline=True, store=store)
    receipt = store.receipt()
    if (receipt["sources"] != [dict(checkout=k, commit=r, origin="git-pack") for k, r in sorted(packs)]
            or shutil.disk_usage(store.scratch).free < reserve):
        raise ValueError("Unexpected RoboDojo checkout origin or insufficient remaining space")
    return dict(schema=SCHEMA, role=role, source_commit=commit, catalog_sha256=store.checksum,
                proposal_sha256=sha256(read(SPEC)).hexdigest(), products_lock_sha256=sha256(read(PRODUCTS[role])).hexdigest(),
                base_inputs_sha256=base[1], bases=bases, platform=platform, worker=expected, backend=backend,
                system_packages=system, materials=receipt, sources=records, checkout=checkout,
                wheel_lock_sha256=runtime["lock_sha256"], source_checkouts_checked=True,
                upstream_dependencies_satisfied=False, editable_installation_checked=False,
                simulator_startup_checked=False, built=False, enrolled=False, release_eligible=False, **checked)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--role", required=True, choices=sorted(TARGETS))
    parser.add_argument("--robodojo-products", required=True, type=Path)
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--scratch-directory", required=True, type=Path)
    parser.add_argument("--scratch-free-bytes", required=True, type=int)
    parser.add_argument("--base-inputs", required=True, nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        base = Path(args.base_inputs[0]), args.base_inputs[1]
        with tempfile.TemporaryDirectory(dir=args.scratch_directory) as tmp:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, Path(tmp))
            result = review(store, read, commit, args.scratch_free_bytes, base, args.max_base_tar_bytes,
                            args.role, args.robodojo_products)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, SyntaxError, BadZipFile, TarError,
            subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
