"""Budget one staged offline build. Read-only unless --build or --cache-only is given."""

import argparse
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import check_offline_build as offline, local_build_inventory as inventory, plan_image_release as release
else:
    import check_offline_build as offline
    import local_build_inventory as inventory
    import plan_image_release as release


build = offline.build
staging = offline.offline_staging
updates = offline.updates
docker = offline.offline_docker
OUTPUTS = {"schema", "local_id", "local_tag", "build_check"}
MARKERS = {"schema", "base_images_checked", "target_interpreter_checked"}
HELD = "sim-platform-held-image.v1"
engine_lock = docker.engine_lock


def _unique(entries):
    obj = dict(entries)
    if len(entries) != len(obj):
        raise ValueError("Duplicate JSON field")
    return obj


def _read(path):
    path = Path(path)
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 8 * 1024**2:
        raise ValueError("Expected an ordinary absolute local receipt")
    return path.read_bytes()


def pinned(path, checksum):
    data = _read(path)
    if sha256(data).hexdigest() != checksum:
        raise ValueError("Receipt changed")
    return json.loads(data, object_pairs_hook=_unique)


def _write_new(path, raw):
    with path.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())


def _publish(work, target, raw, request, blockers):
    """Install only verified successes as ordinary receipts. Never overwrite a racing output."""
    if blockers:
        evidence = dict(request, blockers=blockers, original_sha256=sha256(raw).hexdigest(),
                        original_json=raw.decode("utf-8", errors="surrogateescape"))
        raw = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode()
    ready = work / "checked"
    _write_new(ready, raw)
    os.link(ready, target)
    return sha256(raw).hexdigest()


def _hold_failed(work, target, pending, request):
    # Docker can load the tag before the builder writes anything. A matching tag alone
    # cannot tell whether it was created by this process, or authorize reusing it.
    if os.path.lexists(target):
        return
    try:
        _publish(work, target, _read(pending), request, ["incomplete-readback"])
        return
    except (ValueError, OSError, RuntimeError):
        # No trustworthy file, or not enough space for another copy. Preserve the
        # already written intent, even if the child was stopped before --load.
        pass
    try:
        os.link(work / "request.json", target)
    except FileExistsError:
        pass
    except OSError:
        print("Cannot save build hold. Review the local inventory for", request["expected_tag"], file=sys.stderr)


def staged_inputs(staged):
    # Even a consistently copied extra "archive" or "upstream" changes the publisher's tag selection.
    keys = {"role", "source_commit", "capability", "base_images", "local_bases", "material_catalog",
            "native", "offline_materials", "dockerfile", "dockerfile_sha256", "target"}
    capability = staged["capability"]
    if capability != "web":
        keys.update({"local_wheels", "platform_lock_sha256"})
    if capability in {"web", "cpu-resource", "native"}:
        keys.add("local_releases")
    if capability == "native":
        keys.add("native_recipe")
    elif staged.get("native") != {}:
        raise ValueError("Unexpected native payload on a platform build")
    if staged.keys() != keys | MARKERS:
        raise ValueError("Unexpected staged build fields")
    return {k: staged[k] for k in keys}


def inspect_stage(root, stage, inputs, extensions):
    staged_inputs(stage)
    commit, role = stage["source_commit"], stage["role"]
    if not re.fullmatch("[a-f0-9]{40}", commit) or not inventory.ROLE.fullmatch(role):
        raise ValueError("Expected an exact commit and role")
    plan = updates.automatic_plan(root, commit, roles=[role])
    selected = plan["roles"][role]
    if selected["action"] != "build" or plan["source_commit"] != commit:
        raise ValueError("No independent recipe for this role")
    path, checksum = inputs
    data, parent = offline.open_inputs(Path(path), checksum)
    manifest, store, _ = offline.extended_catalog(parent.root / data["material_catalog"], parent, extensions)
    review = updates.material_review(root, plan, store)
    if review["not_indexed"]:
        raise ValueError("Missing indexed inputs")
    expected = staging.expected_materials(store, review["requirements"])
    bases = review["base_inputs"][role]
    arguments = {k: build.pinned(v or stage["base_images"][k]) for k, v in bases.items()}
    bindings = docker.resolve_bindings(Path(path), checksum, arguments, store.root)
    staging.verify(root, stage, commit, role, selected["recipe"], arguments, expected, bindings)
    return manifest, store.root, selected["recipe"]


def expected_tag(root, stage, check=None, cold=False):
    payload = {k: v for k, v in stage.items() if k not in MARKERS}
    commit = stage["source_commit"]
    date = build.git(root, "show", "-s", "--format=%cs", commit).replace("-", "")
    label = build.result_label(commit, date, release.fingerprint(payload), check, cold)
    if not inventory.TAG.fullmatch(label) or len(label) > 128:
        raise ValueError("Invalid build label")
    return inventory.PREFIX + stage["role"] + ":" + label


def verify_result(root, stage, receipt, state, options, tag):
    ident = receipt["local_id"]
    row = state["objects"].get(ident)
    if (receipt["schema"] != "sim-platform-local-image.v1" or receipt["local_tag"] != tag
            or not row or tag not in row["tags"] or row["revision"] != stage["source_commit"]
            or not row["expected_metadata"]
            or {k: v for k, v in receipt.items() if k not in OUTPUTS}
            != {k: v for k, v in stage.items() if k not in MARKERS}):
        raise ValueError("Local build differs from the staged inputs or current Docker tag")
    if options.cache_check:
        check = receipt["build_check"]
        epoch = int(build.git(root, "show", "-s", "--format=%ct", stage["source_commit"]))
        if (check["namespace"] != options.cache_check or check["layers_disabled"] is not options.cold
                or check["source_date_epoch"] != epoch):
            raise ValueError("Cache check does not match the request")
    elif "build_check" in receipt:
        raise ValueError("A cache check is not a normal build")
    docker.check_build(stage["local_bases"], stage["base_images"], tag, ident)
    return ident


@contextmanager
def serial(directory):
    if directory.resolve() != directory or not directory.is_dir():
        raise ValueError("Select the site's ordinary absolute scratch directory")
    with engine_lock() as engine_fd:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield engine_fd
        finally:
            os.close(fd)


def build_arguments(stage, recipe, manifest, options):
    command = [
        stage["capability"],
        "--commit", stage["source_commit"], "--role", stage["role"], "--offline",
        "--material-catalog", str(manifest), "--catalog-sha256", stage["material_catalog"]["sha256"],
        "--local-bases", *options.inputs, "--scratch-directory", str(options.scratch_directory),
    ]
    if stage["capability"] == "native":
        command.extend(["--native-build", recipe["materials"]])
    else:
        for key, ref in stage["base_images"].items():
            if key not in offline.DEFAULTS:
                raise ValueError("Unknown build argument")
            command.extend(["--" + key.lower().replace("_", "-"), ref])
    if options.cache_check:
        command.extend(["--cache-check", options.cache_check])
        if options.cold:
            command.append("--cold")
    return command

def build_command(root, stage, recipe, manifest, options, *, target=None):
    script = staging.builder(root, stage["source_commit"], local_bases=True)
    return [sys.executable, "-E", "-s", "-S", "-B", str(script), *build_arguments(stage, recipe, manifest, options),
            "--expected-stage-sha256", release.fingerprint(stage), "--receipt", str(target or options.build)]


def _cache_limits(sample, options, limits, peak):
    blockers = []
    if sample["cache_upper_bytes"] + peak > options.cache_only:
        blockers.append("cache-limit")
    # The material checkout and BuildKit can occupy the same filesystem at once.
    volume_peak = peak * (2 if sample["same_filesystem"] else 1)
    if sample["engine_free_bytes"] < limits["reserve_bytes"] + volume_peak:
        blockers.append("engine-reserve")
    if sample["scratch_free_bytes"] < options.scratch_free_bytes + volume_peak:
        blockers.append("scratch-reserve")
    return blockers


def validate_cache(options, limits):
    peak = options.peak_bytes
    inventory.validate_limits(limits, peak)
    if (options.cache_check or options.cold or options.existing or options.build
            or type(options.cache_only) is not int or options.cache_only <= 0
            or type(options.scratch_free_bytes) is not int or options.scratch_free_bytes < 0):
        raise ValueError("Specify a positive cache ceiling and a separate scratch reserve without image actions")


def cache_blockers(sample, options, limits, state, origin=None):
    blockers = _cache_limits(sample, options, limits, options.peak_bytes)
    for key in ("ids", "tags", "logical_bytes"):
        if state[key] > limits["max_" + key]:
            blockers.append("max_" + key)
    if origin is not None:
        blockers.extend(_cache_drift(origin, sample))
    return blockers


def _cache_drift(before, after):
    blockers = []
    if before["builder"] != after["builder"]:
        blockers.append("builder-changed")
    if any(before[k] != after[k] for k in ("image_rows", "image_rows_sha256")):
        blockers.append("engine-images-changed")
    return blockers


def cache_readback(before, after, options, limits):
    return _cache_drift(before, after) + _cache_limits(after, options, limits, 0)


def _cache_run(root, stage, recipe, manifest, options, limits, state, engine_fd, origin):
    """Exercise the same target with the cache-only exporter. Never emit a build receipt."""
    peak = options.peak_bytes
    validate_cache(options, limits)
    staging.builder(root, stage["source_commit"], local_bases=True)
    builder = docker.current_builder()
    build.offline_builder((), builder=builder)
    before = inventory.cache_snapshot(options.scratch_directory)
    blockers = cache_blockers(before, options, limits, state, origin)
    if before["builder"] != builder and "builder-changed" not in blockers:
        blockers.append("builder-changed")
    counts = {k: state[k] for k in ("ids", "tags", "logical_bytes")}
    result = dict(schema="sim-platform-cache-only.v1", decision="hold", before=before,
                  role=stage["role"], source_commit=stage["source_commit"], limits_sha256=options.limits[1],
                  staged_sha256=options.staged[1], cache_limit_bytes=options.cache_only, peak_bytes=peak,
                  scratch_reserve_bytes=options.scratch_free_bytes, counters=counts, blockers=blockers,
                  cache_verified=False, deployed=False)
    if blockers:
        return result
    arguments = build_arguments(stage, recipe, manifest, options)
    try:
        result["solve"] = build.main(arguments, cache_stage=stage, engine_fd=engine_fd)
    except (KeyError, ValueError, TypeError, AttributeError, subprocess.SubprocessError, OSError, RuntimeError) as exc:
        print("Cache-only build failed:", exc, file=sys.stderr)
        blockers.append("cache-build-failed")
    after = result["after"] = inventory.cache_snapshot(options.scratch_directory)
    blockers.extend(cache_readback(before, after, options, limits))
    if result.get("solve", {}).get("builder", builder) != builder and "builder-changed" not in blockers:
        blockers.append("builder-changed")
    if after["cache_upper_bytes"] - before["cache_upper_bytes"] > peak:
        blockers.append("cache-growth")
    if not blockers:
        result.update(decision="cache-only", cache_verified=True)
    return result


def run(root, options):
    with serial(options.scratch_directory) as engine_fd:
        return run_locked(root, options, engine_fd=engine_fd)


def inspect_request(root, options):
    stage = pinned(*options.staged)
    limits = pinned(*options.limits)
    manifest, store, recipe = inspect_stage(root, stage, options.inputs, options.extend_catalog)
    scratch = options.scratch_directory
    if scratch.is_relative_to(store / "blobs") or scratch.is_relative_to(store / "manifests"):
        raise ValueError("Keep scratch separate from the catalog")
    if pinned(*options.staged) != stage or pinned(*options.limits) != limits:
        raise ValueError("Build request changed during review")
    return stage, limits, manifest, store, recipe


def run_locked(root, options, *, snapshot=None, preflight=False, before_build=None, engine_fd=None, finish_batch=None,
               cache_origin=None):
    """Use one workstation lock for the full batch, rechecking at execution time."""
    stage, limits, manifest, store, recipe = inspect_request(root, options)
    tag = expected_tag(root, stage, options.cache_check, options.cold)
    state = inventory.snapshot() if snapshot is None else snapshot
    if getattr(options, "cache_only", None) is not None:
        if (snapshot is not None or preflight or engine_fd is None
                or before_build is not None or finish_batch is not None):
            raise ValueError("Cache checks require a single locked request with a fresh inventory")
        return _cache_run(root, stage, recipe, manifest, options, limits, state, engine_fd, cache_origin)
    if cache_origin is not None:
        raise ValueError("Only cache checks accept an engine inventory baseline")
    result = inventory.decide(state, tag, limits, options.peak_bytes)
    result.update(schema="sim-platform-local-build-decision.v1", source_commit=stage["source_commit"],
                  role=stage["role"], tag=tag, staged_sha256=options.staged[1], limits_sha256=options.limits[1],
                  counters={k: state[k] for k in ("ids", "tags", "logical_bytes", "docker_free_bytes")},
                  peak_bytes=options.peak_bytes, built=False, verified=False, deployed=False)
    if result["decision"] == "existing":
        if not options.existing:
            result.update(decision="hold", blockers=["existing-receipt-required"])
        else:
            receipt = pinned(*options.existing)
            if receipt.get("schema") == HELD or inventory.pending_receipt(options.existing[0]):
                return dict(result, decision="hold", blockers=["held-build-receipt"])
            verify_result(root, stage, receipt, state, options, tag)
            result.update(decision="reuse", verified=True, receipt_sha256=options.existing[1])
        return result
    if options.existing:
        raise ValueError("Requested reuse has no matching local image")
    if result["decision"] != "build" or not options.build:
        return result
    path = options.build
    if (path.resolve() != path or os.path.lexists(path) or not path.parent.is_dir() or inventory.pending_receipt(path)
            or path.is_relative_to(store / "blobs") or path.is_relative_to(store / "manifests")):
        raise ValueError("Choose a new receipt outside the material library")
    if options.scratch_free_bytes is None or options.scratch_free_bytes < 0:
        raise ValueError("Building requires a separate scratch free-space reserve")
    workspace = inventory.workspace_blockers(state, limits, options, [options.peak_bytes])
    if workspace:
        return dict(result, decision="hold", blockers=workspace)
    if preflight:
        build_command(root, stage, recipe, manifest, options)
        return result
    if snapshot is not None or engine_fd is None:
        raise ValueError("A build requires the engine lock and a fresh inventory")
    with tempfile.TemporaryDirectory(prefix=inventory.PENDING, dir=path.parent) as temporary:
        work = Path(temporary)
        pending = work / "unverified"
        command = build_command(root, stage, recipe, manifest, options, target=pending)
        command.extend(["--engine-lock-fd", str(engine_fd)])
        request = dict(schema=HELD, blockers=["missing-build-receipt"], role=stage["role"],
                       source_commit=stage["source_commit"], expected_tag=tag, staged_sha256=options.staged[1],
                       limits_sha256=options.limits[1])
        _write_new(work / "request.json", (json.dumps(request, sort_keys=True, indent=2) + "\n").encode())
        if before_build is not None:
            before_build()
        try:
            # Keep the engine reservation while the builder finishes even if the parent is interrupted.
            subprocess.run(command, check=True, stdout=sys.stderr, pass_fds=(engine_fd,))
            raw = _read(pending)
            receipt = json.loads(raw, object_pairs_hook=_unique)
            after = inventory.snapshot()
            ident = verify_result(root, stage, receipt, after, options, tag)
            result.update(decision="built", built=True, verified=True, local_id=ident)
            blocked = growth_blockers(state, after, limits, options, {tag: ident}, options.peak_bytes)
            if not blocked and finish_batch is not None:
                blocked = finish_batch(result, receipt)
            if blocked:
                result.update(decision="hold", blockers=blocked)
            result["receipt_sha256"] = _publish(work, path, raw, request, result["blockers"])
        except BaseException:
            _hold_failed(work, path, pending, request)
            raise
    return result


def growth_blockers(state, after, limits, options, outputs, peak):
    """Compare the actual tag changes and space left after single and aggregate builds."""
    before_tags = {t: i for i, item in state["objects"].items() for t in item["tags"]}
    after_tags = {t: i for i, item in after["objects"].items() for t in item["tags"]}
    blocked = []
    if after_tags != {**before_tags, **outputs}:
        blocked.append("concurrent-tag-change")
    elif set(after["engine_ids"]) != set(state["engine_ids"]).union(outputs.values()):
        blocked.append("concurrent-image-change")
    if (after["ids"] > limits["max_ids"] or after["tags"] > limits["max_tags"]
            or after["logical_bytes"] > limits["max_logical_bytes"]
            or after["logical_bytes"] - state["logical_bytes"] > peak
            or state["docker_free_bytes"] - after["docker_free_bytes"] > peak
            or after["docker_free_bytes"] < limits["reserve_bytes"]
            or shutil.disk_usage(options.scratch_directory).free < options.scratch_free_bytes):
        blocked.append("post-build-capacity")
    return blocked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("staged", "inputs", "limits"):
        parser.add_argument("--" + field, required=True, nargs=2, metavar=("FILE", "SHA256"))
    offline.catalog_arguments(parser)
    parser.add_argument("--peak-bytes", type=int, required=True)
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int)
    parser.add_argument("--cache-check")
    parser.add_argument("--cold", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--existing", nargs=2, metavar=("FILE", "SHA256"))
    action.add_argument("--build", type=Path, metavar="NEW_RECEIPT")
    action.add_argument("--cache-only", type=int, metavar="MAX_TOTAL_CACHE_BYTES",
                        help="Verify a BuildKit solve under a total cache ceiling, without loading or tagging images")
    try:
        args = parser.parse_args(argv)
        args.extend_catalog = offline.catalog_extensions(args, *args.inputs)
        result = run(build.ROOT, args)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result["decision"] == "hold")


if __name__ == "__main__":
    raise SystemExit(main())
