"""Review changed native candidates from a pinned library and optionally populate the local cache.

A completed cache batch can be used for subsequent change detection. Its receipts cannot
enroll images, label a release, establish native qualification or change an existing site.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tarfile import TarError
import tempfile
from zipfile import BadZipFile

from . import build_capability_image as build, build_native_candidate as candidate, build_staged_image as staged
from . import check_robotwin_inputs, local_build_inventory as inventory, native_candidate_context as common
from . import plan_image_updates as updates, store_candidate_products as products
from .image_materials import MaterialCatalog


PROFILE = "sim-platform-native-inputs.v1"
SCHEMA = "sim-platform-native-cache-batch.v1"
ROLES = frozenset(candidate.TARGETS)


def digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Require a lowercase SHA-256 digest")
    return value


def manifest(library, record, name):
    if (set(record) != {"batch", "sha256"} or not isinstance(record["batch"], str)
            or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]{0,149}", record["batch"])):
        raise ValueError("Require a local manifest batch name, never a path")
    return library / "manifests" / record["batch"] / name, digest(record["sha256"])


def inputs(library, profile):
    fields = {"schema", "catalog", "libero_catalog", "base_inputs", "products_sha256",
              "fork_repack_sha256", "torch_cuda_arch_list", "peak_bytes"}
    if (set(profile) != fields or profile["schema"] != PROFILE or not isinstance(profile["peak_bytes"], dict)
            or set(profile["peak_bytes"]) != ROLES
            or any(type(n) is not int or n <= 0 for n in profile["peak_bytes"].values())
            or not isinstance(profile["torch_cuda_arch_list"], str)):
        raise ValueError("Require a native profile with one positive byte budget per role")
    check_robotwin_inputs.architecture_list(profile["torch_cuda_arch_list"])
    digest(profile["fork_repack_sha256"])
    pin = digest(profile["products_sha256"])
    # LIBERO's double-build record binds its original catalog, including the builder wheels.
    return dict(base=manifest(library, profile["base_inputs"], "inputs.json"),
                catalog=manifest(library, profile["catalog"], "catalog.json"),
                libero=manifest(library, profile["libero_catalog"], "catalog.json"),
                products=(library / "manifests" / ("products-" + pin) / "index.json", pin))


def ordinary(directory):
    return directory.resolve() == directory and directory.is_dir()


def checkout(commit):
    if (not re.fullmatch("[0-9a-f]{40}", commit)
            or build.git(build.ROOT, "rev-parse", "HEAD") != commit
            or build.git(build.ROOT, "status", "--porcelain")):
        raise ValueError("Use the exact clean local revision")


def ancestor(previous, commit):
    if not isinstance(previous, str) or not re.fullmatch("[0-9a-f]{40}", previous):
        raise ValueError("Use a complete source commit")
    updates.git(build.ROOT, "merge-base", "--is-ancestor", previous, commit)


def candidate_roles(commit):
    """Keep the full input profile while selecting only roles without independent recipes at this commit."""
    raw = updates.git(build.ROOT, "cat-file", "blob", commit + ":" + updates.CATALOG)
    catalog = json.loads(raw, object_pairs_hook=staged._unique)
    return [role for role in sorted(ROLES) if updates.capability(role, catalog[role]) is None]


def selection(commit, roles, previous):
    if (not roles or len(roles) != len(set(roles)) or set(roles) - ROLES
            or ROLES != updates.NATIVE_PROPOSALS):
        raise ValueError("Select distinct native candidate roles")
    if previous is not None:
        ancestor(previous, commit)
    changes = updates.plan(build.ROOT, commit, roles=roles, initial=previous is None, base=previous)
    rows = changes["roles"]
    if changes["source_commit"] != commit or set(rows) != set(roles):
        raise ValueError("Change plan differs from the selected checkout")
    decisions = {}
    for role, row in rows.items():
        # A plan may report unchanged inputs even for a role with an independent recipe.
        if row["capability"] is not None:
            raise ValueError("Role has an independent build recipe: " + role)
        if row["action"] == "hold" and row.get("blocker") == "no-independent-build":
            decisions[role] = "review"
        elif previous and row["action"] == "unchanged" and not row["paths"]:
            decisions[role] = "reuse"
        else:
            raise ValueError("Role is no longer a held candidate: " + role)
    return decisions


def validate_cache(role, commit, review_sha, result):
    before, after = result["before"], result["after"]
    if (result["schema"] != "sim-platform-native-candidate.v1" or result["source_commit"] != commit
            or result["role"] != role or result["target"] != candidate.TARGETS[role]
            or result["review_sha256"] != review_sha or result["release_eligible"] is not False
            or result["loaded"] is not False or result["local_tag"] is not None or "local_id" in result
            or not result["solve"]["build_ref"] or result["solve"]["builder"] != before["builder"]
            or staged._cache_drift(before, after)
            or after["cache_upper_bytes"] > result["cache_limit_bytes"]
            or after["cache_upper_bytes"] - before["cache_upper_bytes"] > result["peak_bytes"]):
        raise ValueError("Expected an unchanged image inventory and a cache receipt for " + role)


def previous_rows(options, roles):
    if not options.since:
        return None, {}
    path, pin = options.since
    record = staged.pinned(path, pin)
    if (record["schema"] != SCHEMA or record["profile_sha256"] != options.profile[1]
            or record["release_eligible"] is not False or record["mode"] != "cache"
            or record["deployed"] is not False or record["complete"] is not True
            or set(record["roles"]) != set(roles)):
        raise ValueError("Use an intact previous cache batch with the same profile and roles, or --initial")
    base = record["source_commit"]
    for role, item in record["roles"].items():
        ancestor(item["source_commit"], base)
        review = staged.pinned(Path(path).parent / (role + ".review.json"), digest(item["review_sha256"]))
        if review["role"] != role or review["source_commit"] != item["source_commit"]:
            raise ValueError("Unexpected native review origin")
        result = staged.pinned(Path(path).parent / (role + ".cache.json"), digest(item["cache_sha256"]))
        validate_cache(role, item["source_commit"], item["review_sha256"], result)
    return base, record["roles"]


def write(path, document):
    raw = (json.dumps(document, sort_keys=True, allow_nan=False) + "\n").encode()
    staged._write_new(path, raw)
    return sha256(raw).hexdigest()


def reuse(row, previous, output, role):
    # Copy only pinned, small JSON proofs so the next comparison does not depend on a chain of old folders.
    for kind in ("review", "cache"):
        name = role + "." + kind + ".json"
        raw = staged._read(Path(previous).parent / name)
        if sha256(raw).hexdigest() != row[kind + "_sha256"]:
            raise ValueError("Previous native receipt changed")
        staged._write_new(output / name, raw)
    return dict(row, action="reuse")

def prepare(role, options, profile, paths, restored, scratch):
    """Derive all role-specific paths from the library. Never pass a profile value as a command or Dockerfile."""
    path, pin = paths["libero" if role == candidate.libero.ROLE else "catalog"]
    store = MaterialCatalog(path, pin, scratch)
    read = common.committed_reader(build.ROOT, options.commit)
    base, limit = paths["base"], options.max_base_tar_bytes
    reserve, commit = options.scratch_free_bytes, options.commit
    args = argparse.Namespace(role=role, source_receipt=None, compiler_archive=None, cuda_directory=None,
                              load_candidate=None, solve_only=True, peak_bytes=profile["peak_bytes"][role],
                              limits=options.limits, cache_only=options.cache_only, material_catalog=path,
                              base_inputs=base[0], scratch_directory=options.scratch_directory,
                              scratch_free_bytes=reserve, max_base_tar_bytes=limit)
    fork = {}
    if role in (candidate.robocasa.ROLE, "policy-openpi-robocasa"):
        source = args.source_receipt = restored / "robocasa" / "source.json"
        fork = dict(repack=profile["fork_repack_sha256"], receipt=(source, sha256(staged._read(source)).hexdigest()))
    shared = store, read, commit, reserve, base, limit
    if role == candidate.robocasa.ROLE:
        result = candidate.robocasa.review(store, read, reserve, **fork)
        result["simulation_context"] = candidate.robocasa_recipe.stage(store, read, result, commit, reserve, base, limit)
        result["source_commit"] = commit
    elif role == candidate.oft.ROLE:
        result = candidate.oft.review(*shared)
    elif role == candidate.libero.ROLE:
        folder = args.libero_products = restored / "libero"
        result = candidate.libero.review(*shared, folder, sha256(staged._read(folder / "proposal/review.json")).hexdigest())
    elif role in candidate.openpi.TARGETS:
        args.openpi_products = restored / "openpi"
        result = candidate.openpi.review(store, read, role, commit, reserve, base, limit, args.openpi_products, **fork)
    elif role == candidate.octo.ROLE:
        args.octo_products = restored / "octo"
        result = candidate.octo.review(*shared, args.octo_products)
    elif role == candidate.robotwin.ROLE:
        args.cuda_directory = restored / "cuda"
        args.sdist_products = restored / "sdists"
        proof = args.sdist_products / "proposal/review.json"
        product_sha = sha256(staged._read(proof)).hexdigest()
        compiler = digest(staged.pinned(proof, product_sha)["plan"]["compiler_archive"]["sha256"])
        args.compiler_archive = products.blob(options.library, compiler)
        result = candidate.robotwin.review(*shared, args.sdist_products, product_sha, args.compiler_archive,
                                           args.cuda_directory, profile["torch_cuda_arch_list"])
    elif role in candidate.robodojo.TARGETS:
        args.robodojo_products = restored / role
        result = candidate.robodojo.review(*shared, role, args.robodojo_products)
    else:
        raise ValueError("Unknown native role")
    candidate.validate_scope(args, result, commit)
    if result["catalog_sha256"] != pin or result["built"] is not False:
        raise ValueError("Unexpected native review")
    target = options.output / (role + ".review.json")
    args.review = (target, write(target, result))
    return args


def run(options):
    checkout(options.commit)
    if (not ordinary(options.library) or not ordinary(options.scratch_directory)
            or not ordinary(options.output.parent) or os.path.lexists(options.output)
            or any(p.is_relative_to(root) for p in (options.scratch_directory, options.output)
                   for root in (options.library, build.ROOT))
            or options.scratch_free_bytes < 0 or options.max_base_tar_bytes <= 0
            or (options.cache_only is not None and options.cache_only <= 0)):
        raise ValueError("Use external scratch, a fresh output directory and explicit capacity limits")
    profile = staged.pinned(*options.profile)
    paths = inputs(options.library, profile)
    roles = candidate_roles(options.commit) if options.role is None else options.role
    if not roles:
        raise ValueError("No native candidates remain at this commit")
    if set(roles) - ROLES:
        raise ValueError("Unknown candidate role")
    base, previous = previous_rows(options, roles)
    decisions = selection(options.commit, roles, base)
    changed = [role for role in sorted(roles) if decisions[role] == "review"]
    limits = staged.pinned(*options.limits)
    for role in changed:
        inventory.validate_limits(limits, profile["peak_bytes"][role])
    options.output.mkdir(mode=0o700)
    summary = dict(schema=SCHEMA, source_commit=options.commit, profile_sha256=options.profile[1],
                   limits_sha256=options.limits[1], previous_sha256=options.since[1] if base else None,
                   mode="cache" if options.cache_only else "review", roles={}, complete=True,
                   release_eligible=False, deployed=False)
    write(options.output / "request.json", dict(source_commit=options.commit, decisions=decisions,
                                               profile_sha256=options.profile[1], mode=summary["mode"]))
    for role in roles:
        if role not in changed:
            summary["roles"][role] = reuse(previous[role], options.since[0], options.output, role)
    with tempfile.TemporaryDirectory(dir=options.scratch_directory) as work:
        restored = Path(work) / "products"
        needs = sorted(set(changed) & products.SELECTION.keys())
        if needs:
            summary["restored"] = products.restore(*paths["products"], restored, options.scratch_free_bytes, needs)
        # Check the entire selected batch before starting a single Docker solve.
        requests = {}
        for role in changed:
            print("Reviewing", role, file=sys.stderr, flush=True)
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                request = prepare(role, options, profile, paths, restored, Path(tmp))
            requests[role] = request
            summary["roles"][role] = dict(action="review", source_commit=options.commit, review_sha256=request.review[1])
        if options.cache_only and requests:
            with staged.serial(options.scratch_directory) as fd:
                origin = None
                for role, request in requests.items():
                    print("Checking cache for", role, file=sys.stderr, flush=True)
                    checkout(options.commit)
                    with tempfile.TemporaryDirectory(dir=work) as tmp:
                        result = candidate.solve(request, fd, Path(tmp))
                    validate_cache(role, options.commit, request.review[1], result)
                    if origin is not None and staged._cache_drift(origin, result["before"]):
                        raise ValueError("Engine changed between native cache solves")
                    origin = result["after"]
                    checksum = write(options.output / (role + ".cache.json"), result)
                    summary["roles"][role].update(action="cache", cache_sha256=checksum)
    checkout(options.commit)
    return summary, write(options.output / "summary.json", summary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--role", choices=sorted(ROLES), action="append")
    for name in ("profile", "limits"):
        parser.add_argument("--" + name, nargs=2, required=True, metavar=("FILE", "SHA256"))
    for name in ("library", "scratch-directory", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("scratch-free-bytes", "max-base-tar-bytes"):
        parser.add_argument("--" + name, type=int, required=True)
    base = parser.add_mutually_exclusive_group(required=True)
    base.add_argument("--initial", action="store_true")
    base.add_argument("--since", nargs=2, metavar=("PREVIOUS_SUMMARY", "SHA256"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--review-only", action="store_true")
    mode.add_argument("--cache-only", type=int, metavar="MAX_CACHE_BYTES")
    options = parser.parse_args(argv)
    try:
        summary, pin = run(options)
    except (KeyError, TypeError, ValueError, AttributeError, OSError, SyntaxError, subprocess.SubprocessError,
            BadZipFile, TarError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(summary=summary, summary_sha256=pin), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
