"""Run the workstation software gate from a clean commit and pinned offline materials."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

from . import build_staged_image as single
from . import local_regression as suite
from . import regression_fixtures, regression_materials, regression_native, regression_source
from . import regression_service_inputs, regression_services, regression_source_fixtures, regression_tools

docker = single.docker
inventory = single.inventory
REPOSITORY = "sim-platform-test/software"


def _write(path, value):
    raw = (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    single._write_new(path, raw)
    return sha256(raw).hexdigest()


def _budget(work, args, peak):
    value = inventory.cache_snapshot(work)
    if value["cache_upper_bytes"] + peak > args.cache_limit_bytes:
        raise ValueError("Insufficient build cache budget for the regression image")
    needed = peak * (2 if value["same_filesystem"] else 1)
    if min(value["engine_free_bytes"], value["scratch_free_bytes"]) < args.reserve_bytes + needed:
        raise ValueError("Insufficient Docker or test workspace reserve")
    return value


def _release(tag, identity, marker):
    # Never remove an image by content ID, or remove tags inherited from another run.
    model = docker.inspect_local(tag)
    if not model or model[0] != identity:
        raise ValueError("Regression tag changed before cleanup")
    data, = inventory.docker("image", "inspect", "--format",
                             '{{index .Config.Labels "sim-platform.io/test-run"}}', "--", identity)
    names, = inventory.docker("image", "inspect", "--format", "{{json .RepoTags}}", "--", identity)
    if (data != marker or json.loads(names) != [tag]
            or inventory.docker("container", "ls", "-aq", "--filter", "ancestor=" + identity)):
        raise ValueError("Regression image belongs to a different run or is still in use")
    inventory.docker("image", "rm", "--no-prune", "--", tag)
    if docker.inspect_local(tag) is not None:
        raise ValueError("Could not confirm retirement of the temporary test tag")


@contextmanager
def _tool_image(work, args, materials, builder, engine_fd):
    if inventory.docker("image", "ls", "-a", "-q", REPOSITORY):
        raise ValueError("A previous test tag remains. Check its private build record before another run")
    marker = secrets.token_hex(12)
    tag = f"{REPOSITORY}:check-{args.commit[:12]}-{marker}"
    bindings = materials["local_bases"]
    reference, = bindings["bindings"]
    docker.matches(bindings["bindings"][reference])
    single.build.offline_builder([], builder=builder)
    iid = work / "iid"
    cmd = ["docker", "buildx", "build", "--builder", builder, "--platform=linux/amd64",
           "--network=none", "--pull=false", "--provenance=false", "--load", "--tag", tag, "--iidfile", str(iid),
           "--build-arg", f"REGRESSION_UID={os.getuid()}", "--build-arg", f"REGRESSION_GID={os.getgid()}",
           "--label", "sim-platform.io/test-run=" + marker, *materials["build_options"], str(work / "kit/context")]
    _write(args.output / "build.json", dict(tag=tag, marker=marker, source_commit=args.commit, builder=builder))
    with (args.output / "build.log").open("xb") as log:
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True, pass_fds=(engine_fd,))
    identity = iid.read_text().strip()
    if not inventory.ID.fullmatch(identity):
        raise ValueError("Unexpected local image ID from the regression build")
    try:
        docker.check_build(bindings, {"PYTHON_IMAGE": reference}, tag, identity)
        if _budget(work, args, 0)["builder"] != builder:
            raise ValueError("Docker builder changed during the regression build")
        _write(args.output / "image.json", dict(local_id=identity, tag=tag))
        yield identity
    finally:
        _release(tag, identity, marker)


def _command(work, results, args, image):
    memory = str(args.memory_mib) + "m"
    cmd = ["docker", "run", "--rm", "--init", "--pull=never", "--read-only", "--network=none", "--cap-drop=ALL",
           "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
           "--cpus", str(args.cpus), "--memory", memory, "--memory-swap", memory, "--pids-limit=960",
           "--tmpfs", f"/tmp:rw,exec,nosuid,nodev,size={args.memory_mib * 5 // 8}m", "--shm-size=192m",
           "--workdir=/project", "--log-driver=none", "--env", "OPENBLAS_NUM_THREADS=1",
           "--env", "OMP_NUM_THREADS=1", "--env", "TZ=UTC", "--env", "LANG=C.UTF-8",
           "--env", "SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT=/fixtures",
           "--env", "SIM_PLATFORM_TEST_EVALUATOR_ROOT=/fixtures/evaluators",
           "--env", "SIM_PLATFORM_TEST_PANDA_ASSETS=/fixtures/" + regression_fixtures.PANDA]
    for path, target, mode in ((work / "source", "/project", ",readonly"),
                               (work / "assets/fixtures", "/fixtures", ",readonly"), (results, "/results", "")):
        cmd.extend(["--mount", f"type=bind,src={path},dst={target}{mode}"])
    if args.include_tools:
        target = regression_tools.MOUNT
        cmd.extend(["--mount", f"type=bind,src={work / 'tools'},dst={target},readonly",
                    "--env", f"PATH={target}/bin:/opt/test-tools/venv/bin:/usr/local/bin:/usr/bin:/bin",
                    "--env", f"SIM_PLATFORM_TEST_NGINX={target}/bin/nginx"])
    if args.services_only:
        cmd.extend(["--mount", f"type=bind,src={work / 'services'},dst=/service-inputs,readonly"])
        target = ["scripts.dev.regression_services", "--commit", args.commit, "--mode", args.services_only]
    elif args.native_only:
        target = ["scripts.dev.regression_native", "--commit", args.commit, "--mode", args.native_only]
    else:
        target = ["scripts.dev.local_regression", "--commit", args.commit, "--output", "/results/suite", "--reports-only"]
    return [*cmd, "--entrypoint=/usr/bin/timeout", image, "--kill-after=30s", str(args.timeout_seconds),
            "/opt/test-tools/venv/bin/python", "-B", "-m", *target]


def check_location(root, args, store):
    path = args.output
    if args.panda_from_catalog != (args.panda_repository is None):
        raise ValueError("Select a Panda repository or the pinned catalog pack")
    common = single.updates.git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    if (any(path.is_relative_to(p) for p in (root, common, store.root))
            or (args.panda_repository is not None and path.is_relative_to(args.panda_repository.resolve()))):
        raise ValueError("Put private test outputs outside the project, Git directory and input stores")


def _check_output(root, args):
    if (os.getuid() == 0 or os.getgid() == 0 or min(args.cpus, args.memory_mib, args.timeout_seconds,
                                                    args.peak_bytes, args.cache_limit_bytes) <= 0
            or args.reserve_bytes < 0):
        raise ValueError("Use a non-root user and positive run limits with a nonnegative reserve")
    if args.services_only and (args.cpus > 8 or args.memory_mib > 16384):
        raise ValueError("Use at most 8 CPUs and 16384 MiB for the disposable service checks")
    path = args.output
    if (path != path.resolve() or path.exists() or not path.parent.is_dir()
            or any(c in str(path) for c in ',\r\n"')):
        raise ValueError("Choose a new absolute output directory without mount delimiters or symlinks")
    _, store = single.offline.open_inputs(Path(args.inputs[0]), args.inputs[1])
    check_location(root, args, store)
    if shutil.disk_usage(path.parent).free < args.reserve_bytes + args.peak_bytes:
        raise ValueError("Insufficient space for test inputs and reserve")


def run(root, args):
    _check_output(root, args)
    if args.native_only == "sources":
        source_manifest, source_pin, libero, sample = args.source_fixtures
        roots = (Path(source_manifest).resolve().parent.parent.parent, Path(libero).resolve())
        if any(args.output.is_relative_to(folder) for folder in roots):
            raise ValueError("Keep test results outside native fixture inputs")
    tree = suite._tree(root, args.commit, checkout=True)
    chain = single.offline.catalog_extensions(args, *args.inputs)
    output = args.output
    with single.serial(output.parent) as engine_fd:
        before = _budget(output.parent, args, args.peak_bytes)
        output.mkdir(mode=0o700)
        results = output / "results"
        results.mkdir(mode=0o700)
        with tempfile.TemporaryDirectory(dir=output) as staging:
            work = Path(staging)
            print("Preparing the offline software environment and fixtures", file=sys.stderr, flush=True)
            kit = regression_materials.stage(root, args.commit, work / "kit", args.reserve_bytes, args.inputs, chain)
            source = regression_source.prepare(root, args.commit, work / "source")
            manifest = Path(args.inputs[0]).absolute().parents[2] / kit["catalog_path"]
            assets = regression_fixtures.prepare(args.panda_repository, args.maniskill_wheel, work / "assets",
                                                 catalog=(manifest, kit["catalog_chain"][-1]),
                                                 panda_from_catalog=args.panda_from_catalog)
            if (source["tree"] != tree or source["commit"] != args.commit or kit["source_commit"] != args.commit
                    or assets["source_commit"] != args.commit):
                raise ValueError("Regression inputs differ from the requested checkout")
            prepared = dict(materials=kit, source=source, fixtures=assets)
            if args.native_only == "sources":
                locked = work / "native-fixtures"
                prepared["native_sources"] = regression_source_fixtures.prepare(
                    root, args.commit, locked, catalog=(Path(source_manifest), source_pin),
                    libero=Path(libero), fixture=Path(sample))
                # Only the disposable checkout receives these ignored directories.
                for name in (".runtimes", ".local-data"):
                    destination = work / "source" / name
                    if os.path.lexists(destination):
                        raise ValueError("Checkout already contains the native fixture destination")
                    (locked / name).rename(destination)
            if args.include_tools:
                prepared["tools"] = regression_tools.stage(
                    root, args.commit, args.inputs, work / "tools", args.reserve_bytes)
            if args.services_only:
                prepared["services"] = regression_service_inputs.stage(
                    root, Path(args.inputs[0]).absolute().parents[2], work / "services", args.services_only)
            inputs = _write(output / "inputs.json", prepared)
            staged = _budget(work, args, args.peak_bytes)
            if single._cache_drift(before, staged):
                raise ValueError("The local builder or image inventory changed before the test build")
            print("Building the temporary regression image", file=sys.stderr, flush=True)
            with _tool_image(work, args, kit, before["builder"], engine_fd) as identity:
                scope = "service checks" if args.services_only else "native checks" if args.native_only else "software suite"
                print("Running the offline " + scope, file=sys.stderr, flush=True)
                with (output / "test.log").open("xb") as log:
                    completed = subprocess.run(_command(work, results, args, identity), check=True,
                                               stdout=subprocess.PIPE, stderr=log, pass_fds=(engine_fd,))
        after = _budget(output, args, 0)
        if single._cache_drift(before, after):
            raise ValueError("The local builder or image inventory differs after test image retirement")
    if suite._tree(root, args.commit, checkout=True) != tree:
        raise ValueError("The source checkout changed during verification")
    receipt = results / "suite" / suite.RECEIPT
    if receipt.resolve() != receipt or os.path.lexists(receipt):
        raise ValueError("Only the outer runner can publish a regression receipt")
    claim = json.loads(completed.stdout, object_pairs_hook=single._unique)
    limits = dict(cpus=args.cpus, memory_mib=args.memory_mib, timeout_seconds=args.timeout_seconds)
    if args.services_only or args.native_only:
        if args.native_only:
            kind = "native"
            report = regression_native.evidence(results / "native", args.native_only, args.commit, tree)
        else:
            kind = "service"
            report = regression_services.evidence(results / "services", args.services_only, args.commit, tree)
        if single.release.fingerprint(claim) != single.release.fingerprint(report):
            raise ValueError(f"Runner output differs from the verified {kind} reports")
        outcome = dict(report, inputs_sha256=inputs, local_id=identity, builder=before["builder"],
                       image_retired=True, images_before=before, images_after=after,
                       test_network="none", run_limits=limits)
        # A supplemental run never issues the software regression gate.
        checksum = _write(output / f"{kind}-checks.json", outcome)
        return {**outcome, f"{kind}_checks_sha256": checksum}
    if not isinstance(claim, dict) or "receipt_sha256" not in claim:
        raise ValueError("Missing the regression runner's independent receipt digest")
    pin = claim.pop("receipt_sha256")
    report = suite._evidence(receipt.parent, args.commit, tree)
    raw = suite.encode(report)
    if pin != sha256(raw).hexdigest() or single.release.fingerprint(claim) != single.release.fingerprint(report):
        raise ValueError("Runner output differs from the verified regression")
    outcome = dict(schema="sim-platform-offline-regression.v1", source_commit=args.commit, source_tree=tree,
                   inputs_sha256=inputs, local_id=identity, builder=before["builder"],
                   image_retired=True, images_before=before, images_after=after,
                   passed=report["passed"], skipped=report["skipped"], receipt_sha256=pin,
                   test_network="none", run_limits=limits,
                   qualified=False, deployed=False)
    runner_pin = _write(output / "runner.json", outcome)
    # Publish the only consumable gate after cleanup and independent report verification.
    # Interrupted writes cannot yield a truncated regression.json.
    with tempfile.TemporaryDirectory(dir=output) as staging:
        pending = Path(staging) / "checked"
        single._write_new(pending, raw)
        os.link(pending, receipt)
    return dict(outcome, receipt=str(receipt), runner_sha256=runner_pin)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--inputs", required=True, nargs=2, metavar=("FILE", "SHA256"))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--services-only", choices=regression_service_inputs.MODES,
                       help="Run only temporary, isolated service tests. Does not issue a software gate.")
    scope.add_argument("--native-only", choices=regression_native.SELECTIONS,
                       help="Run one supplemental test group without issuing a software gate.")
    parser.add_argument("--source-fixtures", nargs=4, metavar=("CATALOG", "SHA256", "LIBERO", "NPZ"),
                        help="For sources only. Supply the pinned build catalog, LIBERO task root and observation.")
    scope.add_argument("--include-tools", action="store_true",
                       help="Require pinned Helm, Node and Nginx fixtures for the offline software suite.")
    single.offline.catalog_arguments(parser)
    regression_fixtures.panda_arguments(parser, required=True)
    parser.add_argument("--maniskill-wheel", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reserve-bytes", type=int, required=True)
    parser.add_argument("--peak-bytes", type=int, required=True)
    parser.add_argument("--cache-limit-bytes", type=int, required=True)
    parser.add_argument("--cpus", type=int, default=8)
    parser.add_argument("--memory-mib", type=int, default=16384)
    parser.add_argument("--timeout-seconds", type=int, default=5400)
    args = parser.parse_args(argv)
    if (args.native_only == "sources") != bool(args.source_fixtures):
        parser.error("--native-only sources and --source-fixtures must be supplied together")
    try:
        result = run(single.build.ROOT, args)
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
