"""Audit the held RoboCasa simulator with its frozen client, policy source and editable dependencies offline."""

import argparse
import ast
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from zipfile import BadZipFile
import zlib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename

from . import check_candidate_sources as sources, check_candidate_wheels as wheels, openpi_sources
from . import evaluation_sources, plan_image_updates as updates
from .image_materials import MaterialCatalog
from .material_targets import target_environment, target_tags


ROLE = "bench-robocasa"
LOADER_PROTOCOL = "robocasa-target50-pretrain.v2"
ENTRY = "examples/robocasa/main.py"


def requirements(setup, name, version):
    """The two pinned setup.py files have literal, unconditional requirements. Never run them."""
    fields = evaluation_sources.setup_fields(setup, name, version)
    entries = ast.literal_eval(fields["install_requires"])
    if not isinstance(entries, list) or not entries or not all(isinstance(a, str) for a in entries):
        raise ValueError("Expected literal editable requirements")
    result = {}
    for raw in entries:
        req = Requirement(raw)
        key = canonicalize_name(req.name)
        if req.url or req.marker or key in result:
            raise ValueError("Expected a unique, unconditional distribution")
        result[key] = req
    return result


def reference_conflicts(store, missing, versions, python):
    """Read same-version wheel metadata as diagnostic evidence only. Never extend the candidate lock."""
    report = {}
    for key, requirement in sorted(missing.items()):
        options = []
        for filename, digest in store.wheels.items():
            if not filename.lower().startswith(key + "-"):
                continue
            name, version, _, tags = parse_wheel_filename(filename)
            if (name == key and requirement.specifier.contains(version, prereleases=True)
                    and tags & target_tags(python)):
                options.append((filename, digest))
        if len(options) != 1:
            continue
        filename, digest = options[0]
        info = wheels.inspect(store, filename, digest, True)
        if not info:
            raise ValueError("Missing indexed reference wheel")
        conflicts = wheels.base_conflicts(key, info, versions, target_environment(python))
        report[key] = {"filename": filename, "sha256": digest,
                       "pinned_conflicts": [row for row in conflicts if row[3] is not None]}
    return report


def simulation_profile(raw, python, versions, metadata, projects):
    """Check only the frozen simulator scope. Preserve the upstream installation diagnostics."""
    from scripts.setup.check_runtime_dependencies import evaluate

    spec = json.loads(raw)
    if spec["schema_version"] != "runtime-dependency-profiles.v1":
        raise ValueError("Unknown runtime dependency profile format")
    profile = spec["profiles"]["robocasa"]
    pins = {**versions, **{name: project["version"] for name, project in projects.items()}}
    required = {"robocasa", "robosuite", "numpy", "numba", "mujoco"}
    expected = {"tianshou==0.4.10", "lerobot==0.3.3"}
    exceptions = profile["upstream_compatibility_exceptions"]
    failures = []
    if (set(projects) != {"robocasa", "robosuite"} or set(versions) & projects.keys()
            or set(profile["require"]) != {f"{name}=={pins.get(name)}" for name in required}
            or len(profile["require"]) != len(required) or profile["install"]):
        failures.append({"error": "RoboCasa simulation profile differs from the five required pins"})
    if (set(exceptions) != {"robocasa"} or len(exceptions["robocasa"]) != 2
            or set(exceptions["robocasa"]) != expected or versions.keys() & {"tianshou", "lerobot"}):
        failures.append({"error": "Only the two recorded training and conversion requirements may be absent"})
    if metadata.keys() != versions.keys():
        failures.append({"error": "Incomplete simulator wheel metadata"})
    distributions = []
    for name, info in sorted(metadata.items()):
        if canonicalize_name(info["Name"]) != name or info["Version"] != versions.get(name):
            failures.append({"error": "Wheel metadata differs from the selected simulator pin", "package": name})
        distributions.append(dict(name=name, version=info["Version"], requires=info.get_all("Requires-Dist", [])))
    for name, source in projects.items():
        distributions.append(dict(name=name, version=source["version"], requires=source["requirements"]))
    result = evaluate(dict(marker_environment=target_environment(python), distributions=distributions), profile)
    result["failures"].extend(failures)
    return dict(result, passed=not result["failures"], profile="robocasa", sha256=sha256(raw).hexdigest(),
                verified_wheel_metadata=len(metadata), installed=False, native_execution=False)


def dependencies(store, read, casa, suite, *, projects=None):
    python, _, versions, *_ = wheels.candidates(ROLE, read)
    solver = suite["qpsolvers"]
    if solver.extras != {"quadprog"} or "quadprog" not in versions:
        raise ValueError("The controller requires qpsolvers with quadprog")
    metadata = {}

    def inspect(*args):
        info = wheels.inspect(*args)
        if info:
            metadata[canonicalize_name(info["Name"])] = info
        return info

    result = wheels.check(store, ROLE, read=read, verify=True, inspect_object=inspect)
    missing, conflicts = {}, []
    for package, declarations in (("robocasa", casa), ("robosuite", suite)):
        for key, requirement in declarations.items():
            if requirement.extras and requirement is not solver:
                raise ValueError("Unreviewed extra on " + key)
            found = versions.get(key)
            if found is None or not requirement.specifier.contains(found, prereleases=True):
                conflicts.append([package, key, str(requirement.specifier), found])
                if found is None:
                    missing[key] = requirement
    if "qpsolvers" in metadata:
        info = metadata["qpsolvers"]
        if "quadprog" not in info.get_all("Provides-Extra", []):
            raise ValueError("Solver no longer provides the pinned extra")
        env = dict(target_environment(python), extra="quadprog")
        if not any(canonicalize_name(r.name) == "quadprog" and (not r.marker or r.marker.evaluate(env))
                   for r in map(Requirement, info.get_all("Requires-Dist", []))):
            raise ValueError("Solver no longer declares the quadprog backend")
        conflicts.extend(row for row in wheels.base_conflicts("qpsolvers", info, versions, env)
                         if row not in result["base_dependency_conflicts"])
    if projects is not None:
        raw = read(sources.build.ROOT / "config/runtime-specs/dependency-profiles.json")
        result["simulation_profile"] = simulation_profile(raw, python, versions, metadata, projects)
    return dict(result, editable_conflicts=conflicts, solver_extra_checked="qpsolvers" in metadata,
                diagnostic_only=reference_conflicts(store, missing, versions, python))


def original_receipt(path, checksum, spec):
    if not path.is_file() or path.absolute() != path.resolve() or path.stat().st_size > 4096:
        raise ValueError("Expected an ordinary, bounded original source receipt")
    raw = path.read_bytes()
    expected = {k: spec[k] for k in ("revision", "content_sha256", "archive_sha256")}
    expected.update(schema="robocasa-pi05-source-installation.v1", status="source_verified", model_ready=False)
    receipt = json.loads(raw)
    if sha256(raw).hexdigest() != checksum or receipt != expected or receipt["model_ready"] is not False:
        raise ValueError("Wrong original RoboCasa source receipt or digest")
    return raw


def policy_source(store, read, repack, receipt):
    """Restore the separately required policy layout in scratch, including its original receipt."""
    from local_platform.evaluation_protocols import catalog
    from local_platform.robocasa_execution import policy

    spec = json.loads(read(updates.SPECS + "policy-pi05-robocasa/source.json"))
    read(updates.SPECS + "policy-pi05-robocasa/checkpoint.json")
    if policy._specifications()[0] != spec:
        raise ValueError("The policy and evaluator require different source inventories")
    path, checksum = receipt
    original = original_receipt(path, checksum, spec)
    names = {row["path"] for row in spec["files"]}
    files = openpi_sources.fork_files(store.root, repack, spec, include=names)
    # The active protocol is checked during staging. The runtime loader also checks its older pin.
    loader = json.loads(read("config/evaluation-protocols/" + LOADER_PROTOCOL + ".json"))
    protocol = catalog.get_protocol(LOADER_PROTOCOL, expected_sha256=catalog.digest(loader))
    entry, = [r for s in protocol["sources"] if s["id"] == "robocasa-openpi"
              for r in s["files"] if r["path"] == ENTRY]
    if files.keys() != names or sha256(files[ENTRY]).hexdigest() != entry["sha256"]:
        raise ValueError("The simulator loader pins a different evaluator")
    root = store.scratch / "sources/openpi-robocasa-source"
    root.mkdir()
    for name, payload in {**files, "installation.json": original}.items():
        # This frozen inventory includes dotfiles. Use the fork archive's canonical path rules.
        dest = root / openpi_sources._path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(payload)
    policy._inventory(root, spec["files"], source=True)
    return {"files": len(files), "receipt_sha256": checksum, "repack_sha256": repack,
            "loader_protocol": LOADER_PROTOCOL, "evaluator_sha256": entry["sha256"],
            "upstream_archive_verified": False, "checkpoint_verified": False}


def review(store, read, reserve, repack, receipt):
    from local_platform.robocasa_execution import native

    inputs = evaluation_sources.selection(read, ROLE)
    proof, _ = sources.stage(inputs, ROLE, read, store, store.scratch, reserve, repack_sha256=repack)
    if shutil.disk_usage(store.scratch).free < reserve + 2 * openpi_sources.MAX_REPACK:
        raise ValueError("Insufficient capacity for the frozen policy sources")
    root = store.scratch / "sources"
    declarations = {}
    identities = {}
    for item, commit in zip(inputs, (native._REVISION, native._SUITE_REVISION), strict=True):
        name, version = evaluation_sources.PROJECTS[item["destination"]]
        folder = root / item["destination"]
        identity = native._source_identity(folder, name, commit)
        deps = declarations[name] = requirements((folder / "setup.py").read_bytes(), name, version)
        identities[name] = {"version": version, "identity_files": len(identity["files"]),
                            "files_sha256": identity["files_sha256"], "requirements": sorted(map(str, deps.values()))}
    config = root / "robocasa-robosuite-source/robosuite/controllers/config/robots/default_pandaomron.json"
    raw = config.read_bytes()
    controller = json.loads(raw)
    if controller["type"] != "HYBRID_MOBILE_BASE" or controller["body_parts"]["arms"]["right"]["type"] != "OSC_POSE":
        raise ValueError("Expected the native PandaOmron controller")
    policy = policy_source(store, read, repack, receipt)
    report = dependencies(store, lambda p: read(p.relative_to(sources.build.ROOT).as_posix()),
                          declarations["robocasa"], declarations["robosuite"], projects=identities)
    return dict(report, schema="sim-platform-robocasa-input-check.v1", source_checkouts_checked=True,
                source=proof, editable=identities, controller_sha256=sha256(raw).hexdigest(),
                policy_source=policy, catalog_sha256=store.checksum, installed=False, native_execution=False)


def committed_reader(root, revision):
    @cache
    def read(path):
        raw = updates.git(root, "cat-file", "blob", revision + ":" + path)
        if raw != (root / path).read_bytes():
            raise ValueError("RoboCasa inputs differ from HEAD")
        return raw

    return read


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--fork-repack-sha256", required=True)
    parser.add_argument("--source-receipt", required=True, nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--check-simulation-context", nargs=2, metavar=("BASE_INPUTS", "SHA256"),
                        help="Check only the recorded simulation scope and assemble a disposable offline context")
    parser.add_argument("--max-base-tar-bytes", type=int, help="Expanded byte limit per base image")
    parser.add_argument("--scratch-root", type=Path)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    args = parser.parse_args(argv)
    if (args.check_simulation_context is None) != (args.max_base_tar_bytes is None):
        parser.error("Supply both base inputs and the per-image limit for the simulation context")
    try:
        root = sources.build.ROOT
        revision = updates.revision(root, "HEAD")

        read = committed_reader(root, revision)

        with tempfile.TemporaryDirectory(dir=args.scratch_root) as tmp:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, Path(tmp))
            receipt, checksum = args.source_receipt
            result = review(store, read, args.min_free_bytes, args.fork_repack_sha256, (Path(receipt), checksum))
            if args.check_simulation_context:
                from .robocasa_recipe import stage

                result["simulation_context"] = stage(store, read, result, revision, args.min_free_bytes,
                                                     args.check_simulation_context, args.max_base_tar_bytes)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, subprocess.CalledProcessError,
            tarfile.TarError, EOFError, BadZipFile, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(result, source_commit=revision), indent=2, sort_keys=True))
    if "simulation_context" in result:
        return 0
    return int(bool(result["missing_sha256"] or result["base_dependency_conflicts"]
                    or result["extra_dependency_conflicts"] or result["unverified_extras"]
                    or result["editable_conflicts"] or not result["solver_extra_checked"]))


if __name__ == "__main__":
    raise SystemExit(main())
