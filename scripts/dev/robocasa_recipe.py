"""Assemble the held RoboCasa simulation context. No Docker, package installation or asset copies."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile

from . import build_capability_image as build, evaluation_sources, offline_oci, plan_image_updates as updates


ROLE = "bench-robocasa"
LOCK = updates.SPECS + "robocasa/image-inputs/evaluation.json"
SYSTEM = updates.SPECS + "maniskill/debian-bookworm-amd64.lock.json"
TREES = ("robocasa-source", "robocasa-robosuite-source")
FORK = "openpi-robocasa-source"


def require_simulation(report):
    """Only the two training and conversion dependencies may be absent in this profile."""
    result = report["simulation_profile"]
    if (report["role"] != ROLE or report["python"] != "3.11" or report["target"] != "linux/amd64"
            or result["profile"] != "robocasa" or result["passed"] is not True or result["failures"]
            or not all(report[flag] is True for flag in (
                "solver_extra_checked", "source_checkouts_checked", "present_payloads_checked"))
            or any(report[key] for key in ("missing_sha256", "unresolved", "unverified_extras",
                                           "base_dependency_conflicts", "extra_dependency_conflicts",
                                           "source_products_unlocked"))
            or not len(report["present"]) == result["verified_wheel_metadata"] == report["wheel_pins"] > 0
            or sorted(report["editable_conflicts"]) != [
                ["robocasa", "lerobot", "==0.3.3", None], ["robocasa", "tianshou", "==0.4.10", None]]):
        raise ValueError("Incomplete or changed RoboCasa simulation dependency closure")


def recipe(read):
    spec = json.loads(read(LOCK))
    runtime, system = spec["runtime"], spec["system_packages"]
    if (set(spec) != {"schema", "role", "entrypoint", "base_image", "runtime_python_image",
                      "system_packages", "runtime"}
            or spec["schema"] != "sim-platform-robocasa-image-inputs.v1" or spec["role"] != ROLE
            or spec["entrypoint"] != ["python", "-m", "local_platform.cluster_pod"]
            or build.pinned(spec["base_image"]) == build.pinned(spec["runtime_python_image"])
            or set(runtime) != {"name", "version", "python", "lock", "lock_sha256", "install_ffmpeg_tool", "imports"}
            or runtime["name"] != "robocasa" or runtime["version"] != "3.11"
            or runtime["python"] != "/app/.runtimes/python/worker/bin/python3.11"
            or runtime["install_ffmpeg_tool"] is not True
            or not {"qpsolvers", "quadprog", "imageio_ffmpeg", "grpc", "google.protobuf"} <= set(runtime["imports"])):
        raise ValueError("Wrong RoboCasa simulator interpreter, media tool or entrypoint")
    lock, = updates.WHEEL_INPUTS[ROLE]
    if (updates.SPECS + "robocasa/" + runtime["lock"] != lock
            or runtime["lock_sha256"] != sha256(read(lock)).hexdigest()
            or system != {"lock": "../maniskill/debian-bookworm-amd64.lock.json",
                          "lock_sha256": sha256(read(SYSTEM)).hexdigest()}):
        raise ValueError("Simulator wheel or system lock differs from the proposal")
    # review() already materialized both Git trees and the independently pinned fork.
    # Keep these out of the wheel layer. Do not run the generic editable installer.
    return {key: spec[key] for key in ("base_image", "runtime_python_image", "system_packages")} | {
        "schema": "sim-platform-runtime-build.v1", "runtimes": [runtime], "sources": []}


def archive_bases(store, spec, receipt, limit):
    path, digest = receipt
    inputs, catalog = offline_oci.open_inputs(Path(path), digest)
    if catalog.root != store.root or type(limit) is not int or limit <= 0:
        raise ValueError("Select the same offline library and a positive per-image layer budget")
    result = {}
    for field in ("base_image", "runtime_python_image"):
        reference = spec[field]
        result[field] = offline_oci.inspect_base(store.root, reference, inputs["known_bases"][reference],
                                                 max_tar_bytes=limit)
    return result


def attach_sources(scratch, materials, report):
    server = scratch / "sources"
    destination = materials / "sources"
    revisions = report["source"]["revisions"]
    if set(revisions) != set(TREES) or any(destination.iterdir()):
        raise ValueError("Expected exactly two Git checkouts and an empty destination")
    entries = []
    for directory in (*TREES, FORK):
        source = server / directory
        if source != source.resolve() or not source.is_dir():
            raise ValueError("Missing ordinary frozen source checkout")
        if directory in revisions:
            if (build.git(source, "rev-parse", "HEAD") != revisions[directory]
                    or any((source / path).exists() or (source / path).is_symlink()
                           for path in evaluation_sources.EXTERNAL[directory])):
                raise ValueError("Unexpected simulator revision or embedded assets")
            entries.append({"destination": directory, "commit": revisions[directory]})
        else:
            receipt = source / "installation.json"
            if (receipt != receipt.resolve() or not receipt.is_file()
                    or sha256(receipt.read_bytes()).hexdigest() != report["policy_source"]["receipt_sha256"]):
                raise ValueError("RoboCasa original receipt changed")
    for directory in (*TREES, FORK):
        (server / directory).rename(destination / directory)
    return entries


def stage(store, read, report, commit, reserve, receipt, limit):
    require_simulation(report)
    spec = recipe(read)
    if (store.checksum != report["catalog_sha256"]
            or spec["runtimes"][0]["lock_sha256"] != report["wheel_lock_sha256"]):
        raise ValueError("RoboCasa preflight and context use different materials")
    bases = archive_bases(store, spec, receipt, limit)
    # Account for repeated copies of wheels across both interpreters before staging.
    groups = build.platform_groups(lambda name: read(updates.LOCKS + name), "native")
    required = sum(pkg["size"] for pkg in build.system_requirements(read(SYSTEM)))
    required += sum(store.blob(store.wheels[n]).stat().st_size for n in report["present"].values())
    for lines in groups.values():
        for _, hashes, candidates in build.wheel_matches(lines, store.wheels, "3.10"):
            required += sum(store.blob(store.wheels[n]).stat().st_size for n in candidates if store.wheels[n] in hashes)
    if reserve < 0 or shutil.disk_usage(store.scratch).free < reserve + required:
        raise ValueError("Insufficient room for RoboCasa simulation materials")
    context = store.scratch / "context"
    build.archive(build.ROOT, commit, build.COMMON, context)
    if (context / LOCK).read_bytes() != read(LOCK) or shutil.disk_usage(store.scratch).free < reserve + required:
        raise ValueError("Archived proposal differs or insufficient remaining space")
    platform = build.platform_wheels(context, "native", None, offline=True, store=store)
    # Keep the partial dependency recipe private and out of the release catalog.
    family = (context / LOCK).parent.parent
    with tempfile.NamedTemporaryFile(dir=family, suffix=".json") as tmp:
        tmp.write(json.dumps(spec).encode())
        tmp.flush()
        _, inventory = build.native_materials(Path(tmp.name), context, offline=True, store=store)
    runtime, = inventory["runtimes"]
    expected = {n: store.wheels[n] for n in report["present"].values()}
    if runtime["staged_wheels"] != expected:
        raise ValueError("Staged RoboCasa wheels differ from the full metadata review")
    materials = context / "native-materials"
    debs = build.debian_packages(materials, None, offline=True, store=store)
    inventory["sources"] = attach_sources(store.scratch, materials, report)
    inventory["robocasa_simulation"] = {
        "files_sha256": {name: row["files_sha256"] for name, row in report["editable"].items()},
        "controller_sha256": report["controller_sha256"],
        "receipt_sha256": report["policy_source"]["receipt_sha256"],
        "profile_sha256": report["simulation_profile"]["sha256"],
    }
    (materials / "inventory.json").write_text(json.dumps(inventory, sort_keys=True) + "\n")
    if shutil.disk_usage(store.scratch).free < reserve:
        raise ValueError("Temporary RoboCasa context exceeded its budget")
    return {"schema": "sim-platform-robocasa-simulation-context.v1", "source_commit": commit,
            "proposal_sha256": sha256(read(LOCK)).hexdigest(), "base_inputs_sha256": receipt[1],
            "bases": bases, "platform": platform, "system_packages": debs, "worker": expected,
            "sources": inventory["sources"], "fork": report["policy_source"],
            "materials": store.receipt(), "editable_installation_checked": False,
            "upstream_dependencies_satisfied": False, "built": False, "enrolled": False}
