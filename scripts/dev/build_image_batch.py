"""Budget an offline batch. --cache-only runs serial solves. Only --build-directory adds local images."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import build_batch_progress, build_staged_image as single, image_handoff
else:
    import build_batch_progress
    import build_staged_image as single
    import image_handoff


def requests(options):
    """One normal, pinned staging receipt per role. No subset or cache-check substitutions."""
    existing = {}
    for pair in options.existing:
        role = single.pinned(*pair)["role"]
        if role in existing:
            raise ValueError("Repeated local build receipt")
        existing[role] = pair
    jobs = {}
    for path, digest, peak in options.staged:
        stage = single.pinned(path, digest)
        role = stage["role"]
        if (not single.inventory.ROLE.fullmatch(role) or role in jobs or stage["source_commit"] != options.commit
                or not peak.isascii() or not peak.isdecimal() or int(peak) <= 0):
            raise ValueError("Expected one staging receipt per role at the exact commit with a positive byte budget")
        reuse = existing.pop(role, None)
        jobs[role] = argparse.Namespace(
            staged=(path, digest), limits=options.limits, inputs=options.inputs, extend_catalog=options.extend_catalog,
            scratch_directory=options.scratch_directory, scratch_free_bytes=options.scratch_free_bytes,
            cache_check=None, cold=False, peak_bytes=int(peak), existing=reuse,
            cache_only=getattr(options, "cache_only", None),
            build=None if reuse or not options.build_directory else options.build_directory / (role + ".json"),
        )
    if not jobs or existing or options.scratch_free_bytes < 0:
        raise ValueError("Expected staged inputs, matching reuse requests and a nonnegative scratch reserve")
    return jobs


def event(root, options, jobs):
    """Do not use an initial selection to patch a site, or substitute locally available bases."""
    if options.initial:
        if options.state or options.handoff:
            raise ValueError("Initial builds cannot consume a site ledger or handoff")
        return None
    if not options.state or not options.handoff:
        raise ValueError("Updates need an accepted ledger and pinned handoff")
    prior = single.pinned(*options.handoff)
    defaults = {k: getattr(options, k.lower()) for k in single.offline.DEFAULTS}
    current = image_handoff.review(root, options.commit, options.state, Path(options.inputs[0]),
                                   options.inputs[1], defaults, extensions=options.extend_catalog)
    if (single.release.fingerprint(current) != single.release.fingerprint(prior)
            or current["decision"] != "build" or current["rebuild"] != sorted(jobs)):
        raise ValueError("Stale, incomplete or blocked site build request")
    for role, job in jobs.items():
        stage = single.pinned(*job.staged)
        if (stage["base_images"] != current["roles"][role]["base_images"]
                or stage["material_catalog"]["sha256"] != current["catalog_sha256"]):
            raise ValueError("Staged base or catalog differs from the site event")
    return current["event_id"]


def preflight(root, options, jobs, state):
    limits = single.pinned(*options.limits)
    rows = {k: single.run_locked(root, job, snapshot=state, preflight=True) for k, job in jobs.items()}
    existing = {tag for item in state["objects"].values() for tag in item["tags"]}
    new = [r["peak_bytes"] for r in rows.values() if r["tag"] not in existing]
    # Count each job's worst case. A planned shared layer is not evidence of available disk.
    blocked = single.inventory.capacity_blockers(state, limits, len(new), sum(new))
    if any(r["decision"] == "hold" for r in rows.values()):
        blocked.append("role-held")
    blocked.extend(single.inventory.workspace_blockers(state, limits, options, new))
    return dict(schema="sim-platform-local-image-batch.v1", source_commit=options.commit, roles=rows,
                decision="hold" if blocked else "build" if new else "reuse", blockers=sorted(blocked),
                additional_tags=len(new), reserved_bytes=sum(new), built=[], deployed=False)


def cache_series(root, options, jobs, identifier, engine_fd, check):
    """One engine reservation, serial cache solves, no ordinary build outputs."""
    if (options.existing or options.build_directory or options.record_progress or options.resume
            or engine_fd is None):
        raise ValueError("Cache batches cannot consume, resume or issue image receipts")
    limits = single.pinned(*options.limits)
    for job in jobs.values():
        single.validate_cache(job, limits)
        single.inspect_request(root, job)
    check()
    state = single.inventory.snapshot()
    origin = single.inventory.cache_snapshot(options.scratch_directory)
    pre_stage = getattr(options, "cache_origin", None)
    blocked = {b for job in jobs.values() for b in single.cache_blockers(origin, job, limits, state, pre_stage)}
    report = dict(schema="sim-platform-cache-batch.v1", source_commit=options.commit,
                  event_id=identifier, limits_sha256=options.limits[1], inputs_sha256=options.inputs[1],
                  cache_limit_bytes=options.cache_only, before=origin, decision="hold", blockers=sorted(blocked),
                  requested=list(jobs), roles={}, checked=[], built=[], additional_tags=0, deployed=False)
    if blocked:
        return report
    for index, (role, job) in enumerate(jobs.items(), 1):
        check()
        print(f"Cache check {index}/{len(jobs)} {role}", file=sys.stderr, flush=True)
        result = single.run_locked(root, job, engine_fd=engine_fd, cache_origin=origin)
        report["roles"][role] = result
        if result["decision"] != "cache-only" or not result["cache_verified"]:
            report["blockers"] = result["blockers"]
            return report
        report["checked"].append(role)
    # A longer batch must still bind the original first stage and catalog at the end.
    for job in jobs.values():
        single.pinned(*job.staged)
    single.inspect_request(root, next(iter(jobs.values())))
    check()
    report["after"] = single.inventory.cache_snapshot(options.scratch_directory)
    report["blockers"] = single.cache_readback(origin, report["after"], options, limits)
    if not report["blockers"]:
        report["decision"] = "cache-only"
    return report


def run(root, options):
    with single.serial(options.scratch_directory) as engine_fd:
        return run_locked(root, options, engine_fd)


def run_locked(root, options, engine_fd):
    """Continue under the reservation acquired before staging or at batch entry."""
    target = options.build_directory
    if target and (target != target.resolve() or not target.is_dir() or any(target.iterdir())):
        raise ValueError("Use an ordinary, absolute, empty output directory")
    jobs = requests(options)
    identifier = event(root, options, jobs)

    def check():
        if event(root, options, jobs) != identifier:
            raise ValueError("The site event changed during the batch")

    if getattr(options, "cache_only", None) is not None:
        return cache_series(root, options, jobs, identifier, engine_fd, check)
    progress = None
    if getattr(options, "record_progress", False) or getattr(options, "resume", None):
        progress = build_batch_progress.Progress(root, options, jobs, identifier)
    initial = single.inventory.snapshot()
    report = preflight(root, options, jobs, initial)
    report.update(event_id=identifier, limits_sha256=options.limits[1], inputs_sha256=options.inputs[1])
    check()
    if report["decision"] != "build" or not target:
        return report
    # Keep the last receipt private until the entire batch is accounted for.
    # A retry with --existing must not convert a held batch into an all-reuse success.
    requested = [role for role, job in jobs.items() if not job.existing]

    def finish(row, receipt):
        final = single.inventory.snapshot()
        outputs = {}
        for name, item in jobs.items():
            if name == row["role"]:
                stage = single.pinned(*item.staged)
                single.inspect_stage(root, stage, item.inputs, item.extend_catalog)
                single.verify_result(root, stage, receipt, final, item, row["tag"])
            elif single.run_locked(root, item, snapshot=final, preflight=True)["decision"] != "reuse":
                return ["readback-failed"]
            if name in requested:
                built = row if name == row["role"] else report["roles"][name]
                outputs[built["tag"]] = built["local_id"]
        check()
        return single.growth_blockers(initial, final, single.pinned(*options.limits), options,
                                      outputs, report["reserved_bytes"])

    def before_build():
        check()
        if progress:
            progress.before_build(root, jobs)

    for role in requested:
        job = jobs[role]
        result = single.run_locked(root, job, before_build=before_build, engine_fd=engine_fd,
                                   finish_batch=finish if role == requested[-1] else None)
        report["roles"][role] = result
        if result["built"]:
            report["built"].append(role)
        if result["decision"] != "built":
            report.update(decision="hold", blockers=["role-held"])
            return report
        if progress:
            progress.record(job.build, result)
        job.existing = (str(job.build), result["receipt_sha256"])
        job.build = None
    report.update(decision="built")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--initial", action="store_true")
    mode.add_argument("--handoff", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--state", type=Path)
    for key in single.offline.DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"))
    for field in ("inputs", "limits"):
        parser.add_argument("--" + field, nargs=2, required=True, metavar=("FILE", "SHA256"))
    single.offline.catalog_arguments(parser)
    parser.add_argument("--existing", nargs=2, action="append", default=[], metavar=("FILE", "SHA256"))
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int, required=True)
    parser.add_argument("--staged", nargs=3, action="append", required=True, metavar=("FILE", "SHA256", "PEAK_BYTES"))
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--build-directory", type=Path)
    output.add_argument("--cache-only", type=int, metavar="TOTAL_CACHE_BYTES",
                        help="Run offline solves under a total builder cache limit, without image receipts")
    progress = parser.add_mutually_exclusive_group()
    progress.add_argument("--record-progress", action="store_true",
                          help="Save verified prefixes in the new output directory and print their pins to stderr")
    progress.add_argument("--resume", nargs=2, metavar=("FILE", "SHA256"),
                          help="Recheck the last pinned prefix with the same inputs and a new empty --build-directory")
    try:
        args = parser.parse_args(argv)
        args.extend_catalog = single.offline.catalog_extensions(args, *args.inputs)
        result = run(single.build.ROOT, args)
    except (KeyError, ValueError, TypeError, AttributeError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return int(result["decision"] == "hold")


if __name__ == "__main__":
    raise SystemExit(main())
