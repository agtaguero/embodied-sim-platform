"""Rebuild a reviewed native candidate offline. Cache only, or load one local test image."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tarfile import TarError
import tempfile
from zipfile import BadZipFile

from . import build_capability_image as build, build_staged_image as single
from . import check_oft_inputs as oft, check_robocasa_inputs as robocasa, native_candidate_context as shared
from . import libero_candidate as libero, local_build_inventory as inventory, offline_docker as docker
from . import offline_staging, openpi_candidate as openpi, robocasa_recipe
from . import octo_candidate as octo, robodojo_candidate as robodojo, robotwin_candidate as robotwin
from .image_materials import MaterialCatalog


TARGETS = {robocasa.ROLE: "robocasa-bench", oft.ROLE: "oft-candidate", libero.ROLE: "libero-bench",
           **openpi.TARGETS, octo.ROLE: octo.TARGET, robotwin.ROLE: "robotwin-bench", **robodojo.TARGETS}
PRODUCT_ARGUMENTS = {
    libero.ROLE: "libero_products", octo.ROLE: "octo_products", robotwin.ROLE: "sdist_products",
    **dict.fromkeys(openpi.TARGETS, "openpi_products"), **dict.fromkeys(robodojo.TARGETS, "robodojo_products"),
}


def validate_scope(options, reviewed, commit):
    if (reviewed["source_commit"] != commit or reviewed["role"] != options.role
            or build.git(build.ROOT, "status", "--porcelain")):
        raise ValueError("Use a clean checkout of the reviewed role and commit")
    product = PRODUCT_ARGUMENTS.get(options.role)
    supplied = {key for key in set(PRODUCT_ARGUMENTS.values()) if getattr(options, key, None) is not None}
    if supplied != ({product} if product else set()):
        raise ValueError("Supply only the product directory for the reviewed role")
    if product:
        directory = getattr(options, product)
        if not directory.is_dir() or directory.resolve() != directory:
            raise ValueError("Use an ordinary absolute product directory")
    compiler = getattr(options, "compiler_archive", None)
    cuda = getattr(options, "cuda_directory", None)
    if options.role == robotwin.ROLE:
        if (compiler is None or cuda is None or not compiler.is_file() or compiler.resolve() != compiler
                or not cuda.is_dir() or cuda.resolve() != cuda or reviewed.get("schema") != robotwin.SCHEMA
                or reviewed.get("compiled") is not False or reviewed.get("double_build_checked") is not True):
            raise ValueError("RoboTwin requires its reviewed compiler, CUDA and double-built toppra inputs")
    elif compiler is not None or cuda is not None:
        raise ValueError("Only RoboTwin accepts compiler inputs")
    if options.role in {*robodojo.TARGETS, robotwin.ROLE, octo.ROLE}:
        if (options.source_receipt is not None or reviewed.get("release_eligible") is not False
                or reviewed.get("enrolled") is not False or reviewed.get("built") is not False):
            raise ValueError("Use an unbuilt candidate review and catalog sources")
        if options.role == octo.ROLE:
            octo.validate_scope(options, reviewed)
        if options.role in robodojo.TARGETS and (
                reviewed.get("schema") != robodojo.SCHEMA or reviewed.get("upstream_dependencies_satisfied") is not False):
            raise ValueError("RoboDojo requires a reviewed dependency profile with its recorded exceptions")
        return
    if options.role in openpi.TARGETS:
        return openpi.validate_scope(options, reviewed)
    if options.role == libero.ROLE:
        if (options.source_receipt is not None or reviewed.get("schema") != libero.SCHEMA
                or reviewed.get("double_build_checked") is not True or reviewed.get("release_eligible") is not False):
            raise ValueError("LIBERO requires a reviewed double build and its ordinary product directory")
    elif options.role == robocasa.ROLE:
        if (options.source_receipt is None
                or reviewed["simulation_context"]["schema"] != "sim-platform-robocasa-simulation-context.v1"):
            raise ValueError("RoboCasa requires a reviewed simulation context and the source receipt")
    elif options.role != oft.ROLE or options.source_receipt is not None or reviewed["schema"] != oft.SCHEMA:
        raise ValueError("OFT requires a reviewed context with both source packs and no external receipt")


def prepare(options, expected, commit, scratch):
    """Reassemble from approved content, never from an unpacked context or a user-supplied Dockerfile."""
    read = shared.committed_reader(build.ROOT, commit)
    store = MaterialCatalog(options.material_catalog, expected["catalog_sha256"], scratch)
    if options.role == robocasa.ROLE:
        fork = expected["policy_source"]
        report = robocasa.review(store, read, options.scratch_free_bytes, fork["repack_sha256"],
                                 (options.source_receipt, fork["receipt_sha256"]))
        base = options.base_inputs, expected["simulation_context"]["base_inputs_sha256"]
        report["simulation_context"] = robocasa_recipe.stage(
            store, read, report, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes)
        report["source_commit"] = commit
        recipe = robocasa_recipe.recipe(read)
    elif options.role == oft.ROLE:
        base = options.base_inputs, expected["base_inputs_sha256"]
        report = oft.review(store, read, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes)
        recipe = oft.recipe(read)
    elif options.role == libero.ROLE:
        base = options.base_inputs, expected["base_inputs_sha256"]
        report = libero.review(store, read, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes,
                               options.libero_products, expected["products_sha256"])
        recipe = libero.recipe(read)
    elif options.role in openpi.TARGETS:
        base = options.base_inputs, expected["base_inputs_sha256"]
        report = openpi.reassemble(store, read, options, expected, commit, base)
        recipe = openpi.recipe(read)
    elif options.role == octo.ROLE:
        base = options.base_inputs, expected["base_inputs_sha256"]
        report = octo.reassemble(store, read, options, expected, commit, base)
        recipe = octo.recipe(read)
    elif options.role == robotwin.ROLE:
        base = options.base_inputs, expected["base_inputs_sha256"]
        report = robotwin.review(store, read, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes,
                                 options.sdist_products, expected["products_sha256"], options.compiler_archive,
                                 options.cuda_directory, expected["torch_cuda_arch_list"])
        recipe = robotwin.recipe(read)
    elif options.role in robodojo.TARGETS:
        base = options.base_inputs, expected["base_inputs_sha256"]
        report = robodojo.review(store, read, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes,
                                 options.role, options.robodojo_products)
        recipe = robodojo.recipe(read)
    else:
        raise ValueError("Unsupported native candidate role")
    if report != expected:
        raise ValueError("Reassembled inputs differ from the reviewed candidate context")
    arguments = {"PYTHON_IMAGE": recipe["base_image"], "NATIVE_PYTHON_IMAGE": recipe["runtime_python_image"]}
    return docker.resolve_bindings(*base, arguments, store.root), arguments


def command(scratch, builder, bindings, arguments, commit, tag, role):
    contexts, routed = docker.build_contexts(bindings, arguments)
    context = scratch / "context"
    output = ["--load", "--tag", tag] if tag else ["--output=type=cacheonly"]
    # These process limits apply to RUN commands. They do not bound the entire builder daemon.
    args = ["docker", "buildx", "build", "--provenance=false", *output,
            "--ulimit", "cpu=900:930", "--ulimit", "data=34359738368:34359738368",
            "--metadata-file", str(scratch / "metadata.json"), "-f", str(context / "config/kubernetes/images/Dockerfile.native"),
            "--target", TARGETS[role], "--builder", builder, *contexts, "--platform=linux/amd64",
            "--pull=false", "--network=none", "--build-arg", "SIM_BUILD_OFFLINE=1",
            "--build-arg", "NATIVE_RUNTIME_STAGE=native-with-python"]
    for key, value in {**routed, "SOURCE_COMMIT": commit}.items():
        args.extend(["--build-arg", key + "=" + value])
    return [*args, str(context)]


def check_space(options, limits, sample, state, tag, origin=None):
    blocked = single.cache_blockers(sample, options, limits, state, origin)
    if tag:
        if options.role in state["roles"]:
            raise ValueError(f"A local {options.role} candidate already exists. Keep or retire it explicitly")
        blocked.extend(inventory.decide(state, tag, limits, options.peak_bytes)["blockers"])
    if blocked:
        raise ValueError(options.role + " build held: " + ", ".join(sorted(set(blocked))))


def readback(before, after, state, final, options, limits, commit, tag, local_id):
    """Account for exactly one new tag on a load. A cache solve must leave the full image inventory intact."""
    if after["cache_upper_bytes"] - before["cache_upper_bytes"] > options.peak_bytes:
        raise ValueError("Native solve exceeded the cache growth budget")
    if not tag:
        if single.cache_readback(before, after, options, limits):
            raise ValueError("Unexpected image, builder or capacity change during the cache solve")
        return
    old, new = state["objects"], final["objects"]
    if (before["builder"] != after["builder"] or after["image_rows"] != before["image_rows"] + 1
            or set(final["engine_ids"]) != set(state["engine_ids"]) | {local_id}
            or local_id in state["engine_ids"] or set(new) != set(old) | {local_id}
            or any(new[key] != value for key, value in old.items())):
        raise ValueError("Unexpected image inventory change during the candidate load")
    image = new[local_id]
    if (image["tags"] != [tag] or image["other_aliases"] or image["container"] or not image["expected_metadata"]
            or image["revision"] != commit or image["size"] > options.peak_bytes
            or single.cache_blockers(after, argparse.Namespace(**{**vars(options), "peak_bytes": 0}), limits, final)):
        raise ValueError("Unexpected native test image or final budget")


def solve(options, engine_fd, scratch):
    commit = build.git(build.ROOT, "rev-parse", "HEAD")
    reviewed = single.pinned(*options.review)
    validate_scope(options, reviewed, commit)
    offline_staging.builder(build.ROOT, commit, local_bases=True)
    limits = single.pinned(*options.limits)
    inventory.validate_limits(limits, options.peak_bytes)
    if options.scratch_free_bytes < 0 or options.cache_only <= 0 or options.max_base_tar_bytes <= 0:
        raise ValueError("Set the scratch reserve, maximum cache bytes and a positive base limit")
    tag = None
    destination = options.load_candidate
    if destination is not None:
        if destination != destination.resolve() or destination.exists() or not destination.parent.is_dir():
            raise ValueError("Use a fresh absolute directory for the local test receipt")
        date = build.git(build.ROOT, "show", "-s", "--format=%cs", commit).replace("-", "")
        tag = inventory.PREFIX + options.role + ":" + build.result_label(commit, date, options.review[1])
    builder = docker.current_builder()
    build.offline_builder((), builder=builder)
    origin = inventory.cache_snapshot(options.scratch_directory)
    check_space(options, limits, origin, inventory.snapshot(), tag)
    bindings, arguments = prepare(options, reviewed, commit, scratch)
    for item in bindings["bindings"].values():
        docker.matches(item)
    before = inventory.cache_snapshot(options.scratch_directory)
    state = inventory.snapshot()
    check_space(options, limits, before, state, tag, origin)
    if (before["builder"] != builder or build.git(build.ROOT, "rev-parse", "HEAD") != commit
            or build.git(build.ROOT, "status", "--porcelain") or (tag and docker.inspect_local(tag) is not None)):
        raise ValueError("Builder, checkout or intended local tag changed during staging")
    request = dict(schema="sim-platform-native-candidate.v1", role=options.role, source_commit=commit,
                   target=TARGETS[options.role],
                   review_sha256=options.review[1], limits_sha256=options.limits[1],
                   cache_limit_bytes=options.cache_only, peak_bytes=options.peak_bytes, local_tag=tag,
                   before=before, release_eligible=False)
    args = command(scratch, builder, bindings, arguments, commit, tag, options.role)
    metadata = scratch / "metadata.json"
    local_id = None
    if tag:
        destination.mkdir()
        single._write_new(destination / "request.json", json.dumps(request, sort_keys=True).encode())
        subprocess.run(args, check=True, pass_fds=(engine_fd,), stdout=sys.stderr)
        details = json.loads(metadata.read_bytes())
        local_id = details.get("containerimage.config.digest", details["containerimage.digest"])
        docker.check_build(bindings, arguments, tag, local_id)
        result = dict(local_id=local_id, loaded=True)
    else:
        result = dict(solve=build._cache_build(args, metadata, builder, engine_fd), loaded=False)
        for item in bindings["bindings"].values():
            docker.matches(item)
    after = inventory.cache_snapshot(options.scratch_directory)
    readback(before, after, state, inventory.snapshot(), options, limits, commit, tag, local_id)
    result.update(request, after=after)
    if tag:
        single._write_new(destination / "verified.json", json.dumps(result, sort_keys=True).encode())
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--review", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--limits", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--role", choices=sorted(TARGETS), required=True)
    parser.add_argument("--source-receipt", type=Path, help="Required for the RoboCasa simulator and OpenPI fork")
    external = parser.add_mutually_exclusive_group()
    for name in sorted(set(PRODUCT_ARGUMENTS.values())):
        roles = sorted(role for role, arg in PRODUCT_ARGUMENTS.items() if arg == name)
        external.add_argument("--" + name.replace("_", "-"), type=Path, help="Reviewed wheels for " + ", ".join(roles))
    parser.add_argument("--compiler-archive", type=Path, help="RoboTwin compiler input")
    parser.add_argument("--cuda-directory", type=Path, help="RoboTwin CUDA redistributables")
    for name in ("base-inputs", "material-catalog", "scratch-directory"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("max-base-tar-bytes", "peak-bytes", "scratch-free-bytes"):
        parser.add_argument("--" + name, required=True, type=int)
    parser.add_argument("--max-cache-bytes", dest="cache_only", type=int, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--cache-only", dest="solve_only", action="store_true")
    action.add_argument("--load-candidate", type=Path, metavar="NEW_RECEIPT_DIR")
    options = parser.parse_args(argv)
    try:
        with single.serial(options.scratch_directory) as fd, tempfile.TemporaryDirectory(dir=options.scratch_directory) as root:
            result = solve(options, fd, Path(root))
    except (OSError, KeyError, TypeError, ValueError, SyntaxError, subprocess.SubprocessError, BadZipFile, TarError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
