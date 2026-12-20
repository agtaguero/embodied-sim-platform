"""Budget and verify one staged offline workstation build. Read-only unless --build is given."""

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


def _unique(entries):
    obj = dict(entries)
    if len(entries) != len(obj):
        raise ValueError("Duplicate JSON field")
    return obj


def pinned(path, checksum):
    path = Path(path)
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 8 * 1024**2:
        raise ValueError("Expected an ordinary absolute local receipt")
    data = path.read_bytes()
    if sha256(data).hexdigest() != checksum:
        raise ValueError("Receipt changed")
    return json.loads(data, object_pairs_hook=_unique)


def _local_receipt(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 8 * 1024**2:
        raise ValueError("Expected an ordinary absolute local receipt")
    return sha256(path.read_bytes()).hexdigest()


def inspect_stage(root, stage, inputs, extensions):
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
    if (cold and not check) or (check is not None and not build.NAME.fullmatch(check)):
        raise ValueError("A cold build needs a named check")
    purpose = "build" if not check else f"check-{check}-{'cold' if cold else 'warm'}"
    payload = {k: v for k, v in stage.items() if k not in MARKERS}
    commit = stage["source_commit"]
    date = build.git(root, "show", "-s", "--format=%cs", commit).replace("-", "")
    label = f"{purpose}-{date}-g{commit[:12]}-{release.fingerprint(payload)[:12]}"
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
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def build_command(root, stage, recipe, manifest, options):
    script = staging.builder(root, stage["source_commit"], local_bases=True)
    command = [
        sys.executable, "-E", "-s", "-S", "-B", str(script), stage["capability"],
        "--commit", stage["source_commit"], "--role", stage["role"], "--offline",
        "--material-catalog", str(manifest), "--catalog-sha256", stage["material_catalog"]["sha256"],
        "--local-bases", *options.inputs, "--scratch-directory", str(options.scratch_directory),
        "--receipt", str(options.build),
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


def run(root, options):
    with serial(options.scratch_directory):
        return run_locked(root, options)


def run_locked(root, options, *, snapshot=None, preflight=False, before_build=None):
    """Use one workstation lock for the full batch, rechecking at execution time."""
    stage = pinned(*options.staged)
    limits = pinned(*options.limits)
    manifest, store, recipe = inspect_stage(root, stage, options.inputs, options.extend_catalog)
    tag = expected_tag(root, stage, options.cache_check, options.cold)
    scratch = options.scratch_directory
    if scratch.is_relative_to(store / "blobs") or scratch.is_relative_to(store / "manifests"):
        raise ValueError("Keep scratch separate from the catalog")
    if pinned(*options.staged) != stage or pinned(*options.limits) != limits:
        raise ValueError("Build request changed during review")
    state = inventory.snapshot() if snapshot is None else snapshot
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
            verify_result(root, stage, receipt, state, options, tag)
            result.update(decision="reuse", verified=True, receipt_sha256=options.existing[1])
        return result
    if options.existing:
        raise ValueError("Requested reuse has no matching local image")
    if result["decision"] != "build" or not options.build:
        return result
    path = options.build
    if (path.resolve() != path or os.path.lexists(path) or not path.parent.is_dir()
            or path.is_relative_to(store / "blobs") or path.is_relative_to(store / "manifests")):
        raise ValueError("Choose a new receipt outside the material library")
    if options.scratch_free_bytes is None or options.scratch_free_bytes < 0:
        raise ValueError("Building requires a separate scratch free-space reserve")
    command = build_command(root, stage, recipe, manifest, options)
    if shutil.disk_usage(scratch).free < options.scratch_free_bytes + options.peak_bytes:
        return dict(result, decision="hold", blockers=["scratch-reserve"])
    if preflight:
        return result
    if snapshot is not None:
        raise ValueError("Cannot build from a preflight snapshot")
    if before_build is not None:
        before_build()
    subprocess.run(command, check=True, stdout=sys.stderr)
    digest = _local_receipt(path)
    after = inventory.snapshot()
    ident = verify_result(root, stage, pinned(path, digest), after, options, tag)
    result.update(decision="built", built=True, verified=True, local_id=ident, receipt_sha256=digest)
    before_tags = {t: i for i, item in state["objects"].items() for t in item["tags"]}
    after_tags = {t: i for i, item in after["objects"].items() for t in item["tags"]}
    if after_tags != {**before_tags, tag: ident}:
        result.update(decision="hold", blockers=["concurrent-tag-change"])
    if (after["ids"] > limits["max_ids"] or after["tags"] > limits["max_tags"]
            or after["logical_bytes"] > limits["max_logical_bytes"]
            or after["logical_bytes"] - state["logical_bytes"] > options.peak_bytes
            or after["docker_free_bytes"] < limits["reserve_bytes"]
            or shutil.disk_usage(scratch).free < options.scratch_free_bytes):
        result["decision"] = "hold"
        result["blockers"].append("post-build-capacity")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("staged", "inputs", "limits"):
        parser.add_argument("--" + field, required=True, nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--extend-catalog", nargs=2, action="append", default=[], metavar=("FILE", "SHA256"))
    parser.add_argument("--peak-bytes", type=int, required=True)
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int)
    parser.add_argument("--cache-check")
    parser.add_argument("--cold", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--existing", nargs=2, metavar=("FILE", "SHA256"))
    action.add_argument("--build", type=Path, metavar="NEW_RECEIPT")
    try:
        result = run(build.ROOT, parser.parse_args(argv))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result["decision"] == "hold")


if __name__ == "__main__":
    raise SystemExit(main())
