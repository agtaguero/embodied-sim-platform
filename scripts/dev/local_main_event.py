"""Consume one verified workstation main update. No listener, registry writes or deployment."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from . import build_image_batch as batch, local_regression, main_release, site_build_evidence as evidence, site_delivery as site
else:
    import build_image_batch as batch
    import local_regression
    import main_release
    import site_build_evidence as evidence
    import site_delivery as site


single = batch.single
offline = single.offline


def _encode(data):
    return (json.dumps(data, allow_nan=False, indent=2, sort_keys=True) + "\n").encode()


def _write(path, data):
    raw = _encode(data)
    main_release.write_new(path, raw)
    return sha256(raw).hexdigest()


def _guard(root, state_path, event):
    site.current_main(root, event["source_commit"])
    state, pin = site.accepted_ledger(state_path)
    if pin != event["state_sha256"] or site.epoch(state_path.parent) != event["delivery_epoch"]:
        raise ValueError("Site changed during main event processing")
    return state


def _review(root, args, bases, staging_sizes=None):
    return batch.image_handoff.review(root, args.commit, args.state, Path(args.inputs[0]), args.inputs[1], bases,
                                      extensions=args.extend_catalog, staging_sizes=staging_sizes)


def _request(args, event, bases):
    scratch = args.scratch_directory
    if not args.limits or not args.peaks or not scratch or args.scratch_free_bytes is None:
        raise ValueError("A local build requires pinned limits, peak budgets and a scratch reserve")
    if (scratch != scratch.resolve() or not scratch.is_dir() or args.scratch_free_bytes < 0
            or single.inventory.pending_receipt(scratch / "main")):
        raise ValueError("Use an ordinary absolute scratch directory and nonnegative reserve")
    store = Path(args.inputs[0]).absolute().parents[2]
    if any(folder.is_relative_to(store / part) for folder in (scratch, args.state.parent)
           for part in ("blobs", "manifests")):
        raise ValueError("Keep event files outside sealed materials")
    peaks = single.pinned(*args.peaks)
    if (not isinstance(peaks, dict) or any(type(n) is not int or n <= 0 for n in peaks.values())
            or not set(event["rebuild"]) <= peaks.keys()):
        raise ValueError("Expected positive peak bytes for every selected role")
    evidence._counts(single.pinned(*args.limits), evidence.LIMITS)
    previous = {}
    for pair in args.existing:
        role = single.pinned(*pair)["role"]
        if role not in event["rebuild"] or role in previous:
            raise ValueError("Expected at most one ordinary build receipt per selected role")
        previous[role] = list(pair)
    return dict(schema="sim-platform-main-request.v1", event_id=event["event_id"], inputs=args.inputs,
                extend_catalog=args.extend_catalog, bases=bases, limits=args.limits, peaks=args.peaks,
                existing=previous, scratch_directory=str(scratch), scratch_free_bytes=args.scratch_free_bytes,
                peak_bytes={role: peaks[role] for role in event["rebuild"]})


def _prior_catalog(directory, event):
    # Only probe exact, explicitly supplied ancestors. Never scan the site or read a
    # path from a previous request. The full chain has already passed handoff.review.
    chain = event["catalog_chain"]
    payload = dict(event)
    del payload["event_id"]
    for size in range(len(chain) - 1, 0, -1):
        prior = dict(payload, catalog_chain=chain[:size], catalog_sha256=chain[size - 1])
        identifier = batch.image_handoff.fingerprint(prior)
        if os.path.lexists(directory / identifier):
            return size - 1, identifier
    return None


def _same_materials(root, args, event, count):
    # An additive catalog preserves every old object and indexed key. A lock may
    # nevertheless admit a second wheel (including another name for the same blob).
    previous = (offline.MaterialCatalog(*args.extend_catalog[count - 1], None) if count
                else offline.open_inputs(Path(args.inputs[0]), args.inputs[1])[1])
    current = offline.MaterialCatalog(*args.extend_catalog[-1], None)
    state = _guard(root, args.state, event)
    plan = offline.updates.automatic_plan(root, args.commit, state=state)
    review = offline.updates.material_review(root, plan, current)
    prior = offline.updates.material_review(root, plan, previous)
    if review["not_indexed"] or prior != dict(review, catalog_sha256=previous.checksum):
        return False
    used = {pin for row in review["requirements"] if row["kind"] == "wheel" for pin in row["matches"]}
    return not any(current.wheels[name] in used for name in current.wheels.keys() - previous.wheels.keys())


def _claim(root, args, event, request, directory, prior, blocked, retryable):
    """Return whether this delivery owns the event and any preflight hold."""
    # This anchor is per site, not per scratch directory. Do not hold the site
    # publication lock during staging, engine locking or long-running builds.
    with site.writer(args.state.parent):
        _guard(root, args.state, event)
        if directory.resolve() != directory:
            raise ValueError("Expected an ordinary local event directory")
        if os.path.lexists(directory):
            if not directory.is_dir():
                raise ValueError("Invalid prior main update")
            return False, None
        if _prior_catalog(directory.parent, event) != prior:
            raise ValueError("Another main event claimed a catalog prefix during review")
        # A concurrent claim takes precedence over this delivery's capacity sample.
        held = dict(decision="hold", blockers=sorted(blocked), blocked={}) if blocked else None
        if blocked and retryable:
            return False, held
        directory.mkdir(parents=True, mode=0o700)
        batch.build_batch_progress._sync(directory.parent)
        batch.build_batch_progress._sync(args.state.parent)
        _write(directory / "request.json", dict(request=request, regression_sha256=args.regression[1]))
        _write(directory / "handoff.json", event)
        return True, held


def _read(path):
    return json.loads(single._read(path), object_pairs_hook=site.unique)


def _options(args, request, directory, work, staged, existing, target):
    return argparse.Namespace(
        commit=args.commit, initial=False, state=args.state, handoff=(str(directory / "handoff.json"),
                                                                    staged["handoff_sha256"]),
        inputs=args.inputs, extend_catalog=args.extend_catalog, limits=args.limits,
        scratch_directory=args.scratch_directory, scratch_free_bytes=args.scratch_free_bytes,
        staged=[(str(work / "staged" / (role + ".json")), staged["receipts"][role], str(peak))
                for role, peak in request["peak_bytes"].items()],
        existing=list(existing.values()), build_directory=target, record_progress=bool(target),
        **{key.lower(): value for key, value in request["bases"].items()},
    )


def _stage(root, args, event, request, work, engine_fd, state, current, limits):
    peaks = request["peak_bytes"]
    reserve = args.scratch_free_bytes
    if current["docker_device"] == args.scratch_directory.stat().st_dev:
        reserve = max(reserve, limits["reserve_bytes"])
    work.mkdir(mode=0o700)
    report = offline.check(
        root, args.commit, (), Path(args.inputs[0]), args.inputs[1], request["bases"], state=state,
        extensions=args.extend_catalog, local_bases=True, verify_layers=True,
        stage_directory=work / "staged", min_free_bytes=reserve, stage_peaks=peaks, engine_fd=engine_fd,
    )
    _write(work / "materials.json", report)
    if report["blocked"] or report["staged"] != event["rebuild"] or not report["package_payloads_checked"]:
        return None, dict(decision="hold", blockers=["material-check"],
                          blocked={role: report["roles"][role]["blockers"] for role in report["blocked"]})
    staged = dict(handoff_sha256=sha256(_encode(event)).hexdigest(),
                  receipts={role: report["roles"][role]["staging"]["sha256"] for role in event["rebuild"]})
    return staged, None


def _cache_check(root, args, event, bases):
    # Diagnostic only. Neither consume a one-shot publication claim nor write an
    # ordinary receipt. A later official build must recheck its own full budget.
    request = _request(args, event, bases)
    with single.serial(args.scratch_directory) as engine_fd:
        state = _guard(root, args.state, event)
        limits = single.pinned(*args.limits)
        current = single.inventory.snapshot()
        before = single.inventory.cache_snapshot(args.scratch_directory)
        largest = argparse.Namespace(peak_bytes=max(request["peak_bytes"].values()), cache_only=args.cache_only,
                                     scratch_free_bytes=args.scratch_free_bytes)
        blocked = single.cache_blockers(before, largest, limits, current)
        if blocked:
            return dict(decision="hold", blockers=sorted(blocked))
        with tempfile.TemporaryDirectory(prefix=".main-cache-", dir=args.scratch_directory) as tmp:
            directory = Path(tmp)
            work = directory / "check"
            _write(directory / "handoff.json", event)
            staged, held = _stage(root, args, event, request, work, engine_fd, state, current, limits)
            if held:
                return held
            options = _options(args, request, directory, work, staged, {}, None)
            options.cache_only = args.cache_only
            options.resume = None
            options.cache_origin = before
            result = batch.run_locked(root, options, engine_fd)
            if result["decision"] == "cache-only":
                evidence._same(event, _review(root, args, bases), "final cache handoff")
                evidence._same(request, _request(args, event, bases), "final cache inputs")
                local_regression.verify(root, args.commit, *args.regression)
                _guard(root, args.state, event)
            return dict(decision=result["decision"], blockers=result["blockers"], cache_batch=result)


def _retryable_capacity(blocked, current, limits, new, existing):
    # Retiring unrelated builds can free slots, but the pinned reuse inputs
    # must still coexist with all new outputs under the same policy.
    budget = set(blocked) - {"reserve_bytes", "shared-reserve", "scratch-reserve"}
    if not budget:
        return True
    retained = {single.pinned(*pair)["local_id"] for pair in existing.values()}
    if not retained.issubset(current["objects"]):
        raise ValueError("A pinned reuse image is missing from the local build inventory")
    minimum = dict(max_tags=len(existing) + len(new), max_ids=len(retained) + len(new), max_role_builds=1,
                   max_logical_bytes=sum(current["objects"][key]["size"] for key in retained) + sum(new.values()))
    return all(key in minimum and minimum[key] <= limits[key] for key in budget)


def _preflight(args, request, staging_sizes):
    limits = single.pinned(*args.limits)
    current = single.inventory.snapshot()
    peaks = request["peak_bytes"]
    new = {role: size for role, size in peaks.items() if role not in request["existing"]}
    blocked = single.inventory.capacity_blockers(current, limits, len(new), sum(new.values()))
    if any(current["roles"].get(role, {}).get("build", 0) >= limits["max_role_builds"] for role in new):
        blocked.append("max_role_builds")
    # Staging is serial and includes roles whose finished images will be reused.
    staging = max(max(peak, staging_sizes[role]) for role, peak in peaks.items())
    blocked.extend(single.inventory.workspace_blockers(current, limits, args, new.values(), staging=staging))
    return current, limits, blocked, _retryable_capacity(blocked, current, limits, new, request["existing"])


def _build(root, args, event, request, directory, work, engine_fd, current, limits):
    state = _guard(root, args.state, event)
    staged, held = _stage(root, args, event, request, work, engine_fd, state, current, limits)
    if held:
        return held
    staged_pin = _write(directory / "staged.json", staged)
    output = work / "built"
    output.mkdir(mode=0o700)
    options = _options(args, request, directory, work, staged, request["existing"], output)
    return _batch(root, args, event, work, engine_fd, options, staged_pin)


def _collect(work, prefix, output, report):
    # Keep even the failed intents in their original directories. A second
    # interruption can leave some links, never replace those or trust a copy.
    completed = work / "resumed"
    paths = {row["role"]: Path(row["path"]) for row in prefix}
    paths.update({role: output / (role + ".json") for role in report["built"]})
    if completed.resolve() != completed:
        raise ValueError("Expected an ordinary main receipt directory")
    completed.mkdir(mode=0o700, exist_ok=True)
    for existing in completed.iterdir():
        if (existing.stem not in paths or existing.name != existing.stem + ".json"
                or existing.is_symlink() or not existing.samefile(paths[existing.stem])):
            raise ValueError("Unexpected prior main receipt")
    for role, path in paths.items():
        target = completed / (role + ".json")
        if not os.path.lexists(target):
            os.link(path, target, follow_symlinks=False)
        single.pinned(target, report["roles"][role]["receipt_sha256"])
    batch.build_batch_progress._sync(completed)


def _batch(root, args, event, work, engine_fd, options, staged_pin, prefix=None):
    result = batch.run_locked(root, options, engine_fd)
    if result["decision"] == "hold":
        if prefix and not result["built"]:
            # A preflight hold (e.g. a newer continuation already loaded a tag)
            # must not consume the original event or strand its latest checkpoint.
            return dict(decision="hold", blockers=result["blockers"],
                        blocked={role: row["blockers"] for role, row in result["roles"].items() if row["blockers"]})
        digest = _write(work / "batch.json", result)
        return dict(decision="hold", blockers=result["blockers"], batch_sha256=digest)
    evidence._batch(result, event, single.pinned(*args.limits), args.limits[1])
    if prefix:
        _collect(work, prefix, options.build_directory, result)
    digest = _write(work / "batch.json", result)
    return dict(decision=result["decision"], batch_sha256=digest, staged_sha256=staged_pin,
                handoff_sha256=options.handoff[1])


def _prefix(work, resume):
    # Progress validates the entire request, order, receipts and freshness.
    # It also supports arbitrary batch directories. Here the first attempt
    # must belong to this event and every change of directory to its prefix.
    checkpoint = single.pinned(*resume)
    rows = checkpoint["receipts"]
    parent = work / "built"
    for index, row in enumerate(rows):
        folder = Path(row["path"]).parent
        if folder != parent:
            if not index or folder.parent != work or not folder.name.startswith("resume-"):
                raise ValueError("Batch progress belongs to a different main event")
            previous = dict(checkpoint, receipts=rows[:index])
            prior = parent / batch.build_batch_progress._name(index)
            evidence._same(_read(prior), previous, "previous main checkpoint")
            registry = work.parent / (".batch-resume-" + single.release.fingerprint(previous))
            raw = os.fsencode(folder)
            if single._read(registry / sha256(raw).hexdigest()) != raw:
                raise ValueError("Unregistered main batch continuation")
            parent = folder
    if Path(resume[0]).parent != parent:
        raise ValueError("Main checkpoint must stay in its original directory")
    return rows


def _recheck(root, args, request, directory, work, staged, report, *, engine_fd=None):
    existing = main_release.local_receipts(request, work, report)
    options = _options(args, request, directory, work, staged, existing, None)
    replay = batch.run(root, options) if engine_fd is None else batch.run_locked(root, options, engine_fd)
    if replay["decision"] != "reuse" or replay["built"]:
        raise ValueError("The original local batch is no longer usable")
    for role, item in replay["roles"].items():
        for key in ("tag", "local_id", "staged_sha256", "receipt_sha256", "peak_bytes"):
            evidence._same(item[key], report["roles"][role][key], "local batch " + key)
    return existing


def _recover_report(root, args, event, request, directory, work, engine_fd, options, staged, staged_pin):
    # The runner stopped after writing the batch but before acknowledging it.
    # Verify its final checkpoint as a complete prefix, then pass only a
    # read-only request (no build directory) to the actual batch runner.
    progress = batch.build_batch_progress.Progress(root, options, batch.requests(options), event["event_id"])
    if len(progress.receipts) != len(progress.order):
        raise ValueError("A saved batch requires its final checkpoint")
    report = _read(work / "batch.json")
    digest = sha256(_encode(report)).hexdigest()
    single.pinned(work / "batch.json", digest)
    evidence._batch(report, event, single.pinned(*args.limits), args.limits[1])
    latest = [row["role"] for row in progress.receipts if Path(row["path"]).parent == Path(args.resume[0]).parent]
    if report["built"] and report["built"] != latest:
        raise ValueError("Saved batch differs from the last completed attempt")
    existing = _recheck(root, args, request, directory, work, staged, report, engine_fd=engine_fd)
    for row in progress.receipts:
        path, pin = existing[row["role"]]
        if (row["sha256"] != pin or row["local_id"] != report["roles"][row["role"]]["local_id"]
                or not Path(path).samefile(row["path"])):
            raise ValueError("Final checkpoint and saved batch receipts differ")
    return dict(decision=report["decision"], batch_sha256=digest, staged_sha256=staged_pin,
                handoff_sha256=staged["handoff_sha256"])


def _pending_reuse(directory, request):
    # A fully reused batch has no new roles and cannot emit a build checkpoint.
    return (request["existing"].keys() == request["peak_bytes"].keys()
            and os.path.lexists(directory / "staged.json")
            and not any(os.path.lexists(directory / name) for name in ("verified-batch.json", "result.json")))


def _finish_reuse(root, args, event, request, directory, work, engine_fd, staged, staged_pin):
    path = work / "batch.json"
    saved = os.path.lexists(path)
    if saved:
        report = _read(path)
    else:
        options = _options(args, request, directory, work, staged, request["existing"], None)
        report = batch.run_locked(root, options, engine_fd)
    if report["decision"] != "reuse" or report["built"]:
        raise ValueError("Expected a fully reusable batch without new builds")
    evidence._batch(report, event, single.pinned(*args.limits), args.limits[1])
    if saved:
        digest = sha256(_encode(report)).hexdigest()
        single.pinned(path, digest)
        _recheck(root, args, request, directory, work, staged, report, engine_fd=engine_fd)
    else:
        digest = _write(path, report)
    return dict(decision="reuse", batch_sha256=digest, staged_sha256=staged_pin,
                handoff_sha256=staged["handoff_sha256"])


def _resume(root, args, event, request, directory, work, engine_fd):
    _guard(root, args.state, event)
    if any(os.path.lexists(directory / name) for name in ("result.json", "verified-batch.json")):
        raise ValueError("Cannot resume a held or completed main batch")
    claim = dict(request=request, regression_sha256=args.regression[1])
    single.pinned(directory / "request.json", sha256(_encode(claim)).hexdigest())
    handoff_pin = sha256(_encode(event)).hexdigest()
    single.pinned(directory / "handoff.json", handoff_pin)
    staged = dict(handoff_sha256=handoff_pin, receipts={
        role: sha256(single._read(work / "staged" / (role + ".json"))).hexdigest() for role in event["rebuild"]
    })
    staged_pin = sha256(_encode(staged)).hexdigest()
    single.pinned(directory / "staged.json", staged_pin)
    if not getattr(args, "resume", None):
        if not _pending_reuse(directory, request):
            raise ValueError("No complete reuse request to recover")
        return _finish_reuse(root, args, event, request, directory, work, engine_fd, staged, staged_pin), True
    prefix = _prefix(work, args.resume)
    if os.path.lexists(work / "resumed") and len(prefix) != len(event["rebuild"]) - len(request["existing"]):
        raise ValueError("Receipt collection requires the final main checkpoint")
    output = Path(tempfile.mkdtemp(dir=work, prefix="resume-"))
    options = _options(args, request, directory, work, staged, request["existing"], output)
    options.resume = args.resume
    try:
        if os.path.lexists(work / "batch.json"):
            result = _recover_report(root, args, event, request, directory, work, engine_fd, options, staged, staged_pin)
            return result, True
        return _batch(root, args, event, work, engine_fd, options, staged_pin, prefix), False
    finally:
        if not any(output.iterdir()):
            output.rmdir()


def _repeat(root, args, event, request, directory, work):
    # An interrupted or held attempt is never permission to rebuild. Even a
    # successful one can be reused only after checking all original local tags.
    if directory != directory.resolve() or not directory.is_dir():
        raise ValueError("Invalid prior main update")
    original = directory / "result.json"
    completing = not os.path.lexists(original)
    if completing:
        original = directory / "verified-batch.json"
        if not os.path.lexists(original):
            return dict(decision="hold", blockers=["in-progress-or-interrupted"])
    claim_path = directory / "request.json"
    result = _read(original)
    if completing and result["decision"] not in {"built", "reuse"}:
        raise ValueError("An incomplete batch cannot authorize event completion")
    claim = single.pinned(claim_path, result["claim_sha256"])
    evidence._same(claim, dict(request=request, regression_sha256=args.regression[1]), "local build request")
    if result["decision"] == "hold":
        detail = "batch_sha256" if "batch_sha256" in result else "blocked"
        if set(result) != {"decision", "claim_sha256", "blockers", detail}:
            raise ValueError("Unexpected local hold fields")
        return result
    report = single.pinned(work / "batch.json", result["batch_sha256"])
    evidence._batch(report, event, single.pinned(*args.limits), args.limits[1])
    staged = single.pinned(directory / "staged.json", result["staged_sha256"])
    evidence._same(result, dict(decision=report["decision"], claim_sha256=result["claim_sha256"],
                                 batch_sha256=result["batch_sha256"], staged_sha256=result["staged_sha256"],
                                 handoff_sha256=staged["handoff_sha256"]), "original build result")
    _recheck(root, args, request, directory, work, staged, report)
    return dict(result, decision="reuse", result_sha256=sha256(_encode(result)).hexdigest())


def check_resume(args, event):
    if getattr(args, "resume", None) and (not args.build or event["decision"] != "build"
                                         or not os.path.lexists(args.state.parent / "main-events" / event["event_id"])):
        raise ValueError("Resume requires --build and the exact original claimed main event")


def run(root, args, *, expected_event_id=None):
    cache = getattr(args, "cache_only", None)
    if cache is not None and (type(cache) is not int or cache <= 0 or args.build or args.existing):
        raise ValueError("Use a positive cache limit without ordinary builds or reuse")
    site.current_main(root, args.commit)
    regression = local_regression.verify(root, args.commit, *args.regression)
    bases = {key: getattr(args, key.lower()) for key in offline.DEFAULTS}
    # Keep local capacity estimates out of the immutable event and request receipts.
    staging_sizes = {} if args.build and not getattr(args, "resume", None) else None
    event = _review(root, args, bases, staging_sizes)
    check_resume(args, event)
    if expected_event_id is not None:
        evidence._same(event["event_id"], expected_event_id, "handoff after regression")
    response = dict(schema="sim-platform-main-event.v1", event_id=event["event_id"], source_commit=args.commit,
                    regression_sha256=args.regression[1], passed=regression["passed"], skipped=regression["skipped"],
                    decision=event["decision"], rebuild=event["rebuild"], blocked=event["blocked"],
                    deployment_paths=event["deployment_paths"], duplicate=False, deployed=False)
    if cache is not None:
        response.update(schema="sim-platform-main-cache-check.v1", claimed=False, cache_limit_bytes=cache)
        if event["decision"] == "build":
            response.update(_cache_check(root, args, event, bases))
        return response
    if not args.build or event["decision"] != "build":
        return response
    anchor = args.state.parent / "main-events"
    requested_args, requested_event = args, event
    prior = None
    resume = getattr(args, "resume", None)
    if not resume and not os.path.lexists(anchor / event["event_id"]):
        prior = _prior_catalog(anchor, event)
    replay_prior = prior is not None and _same_materials(root, args, event, prior[0])
    if replay_prior:
        # Re-run verification for the original, shorter chain. Never create a new
        # event with old pins, even if the original disappears during this check.
        args = argparse.Namespace(**dict(vars(args), extend_catalog=args.extend_catalog[:prior[0]]))
        event = _review(root, args, bases)
        evidence._same(event["event_id"], prior[1], "prior catalog event")
        response.update(requested_event_id=response["event_id"], event_id=event["event_id"],
                        selected_catalog_chain=event["catalog_chain"])
    request = _request(args, event, bases)
    directory = anchor / event["event_id"]
    work = args.scratch_directory / ("main-" + event["event_id"])
    # Leave no sticky event when another task owns the engine. A duplicate can
    # still observe a claim while its original build holds the workspace lock.
    claimed = False
    retry_reuse = not resume and _pending_reuse(directory, request)
    if resume or retry_reuse or not replay_prior and not os.path.lexists(directory):
        with single.serial(args.scratch_directory) as engine_fd:
            if resume or retry_reuse and _pending_reuse(directory, request):
                claimed = True
                result, recovered = _resume(root, args, event, request, directory, work, engine_fd)
            elif not retry_reuse and not os.path.lexists(directory):
                current, limits, blocked, retryable = _preflight(args, request, staging_sizes)
                claimed, result = _claim(root, args, event, request, directory, prior, blocked, retryable)
                if not claimed and result is not None:
                    return dict(response, **result, claimed=False)
                if claimed and result is None:
                    result = _build(root, args, event, request, directory, work, engine_fd, current, limits)
                recovered = False
            if claimed:
                claim = dict(request=request, regression_sha256=args.regression[1])
                result["claim_sha256"] = sha256(_encode(claim)).hexdigest()
                if result["decision"] in {"built", "reuse"}:
                    # The engine lock protects the original work. Only a fully
                    # checked batch can be revalidated after an interrupted finish.
                    result_pin = _write(directory / "verified-batch.json", result)
                    if recovered:
                        result = dict(result, decision="reuse")
    if not claimed:
        result = _repeat(root, args, event, request, directory, work)
    if result["decision"] != "hold":
        evidence._same(event, _review(root, args, bases), "final site handoff")
        evidence._same(request, _request(args, event, bases), "final build inputs")
        evidence._same(event, single.pinned(directory / "handoff.json", result["handoff_sha256"]), "pinned handoff")
        single.pinned(directory / "staged.json", result["staged_sha256"])
        single.pinned(work / "batch.json", result["batch_sha256"])
        local_regression.verify(root, args.commit, *args.regression)
    if replay_prior:
        evidence._same(requested_event, _review(root, requested_args, bases), "requested catalog event")
    with site.writer(args.state.parent):
        _guard(root, args.state, event)
        final = directory / "result.json"
        if claimed and result["decision"] == "hold" and (not resume or "batch_sha256" in result):
            single.pinned(directory / "request.json", result["claim_sha256"])
            _write(final, result)
        if result["decision"] in {"built", "reuse"}:
            if not claimed:
                result_pin = result.pop("result_sha256")
            single.pinned(directory / "request.json", result["claim_sha256"])
            if not os.path.lexists(final):
                # Publish the original decision atomically. A competing finisher
                # may already have installed it while we rechecked the images.
                checked = directory / "verified-batch.json"
                single.pinned(checked, result_pin)
                os.link(checked, final, follow_symlinks=False)
                batch.build_batch_progress._sync(directory)
            single.pinned(final, result_pin)
            response["main_completion"] = [result_pin, *args.regression]
    response.update(result, duplicate=not claimed or retry_reuse, directory=str(directory), work=str(work))
    if resume:
        response["resumed"] = True
    if getattr(args, "prepare_release", None) and result["decision"] in {"built", "reuse"}:
        response["prepared_release"] = main_release.prepare(root, args, event, request, directory, work, response)
    return response


def arguments(parser, *, regression=True):
    main_release.arguments(parser)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--expect-main", dest="commit", help="Pin the full local main commit from the caller")
    if not regression:
        source.add_argument("--from-local-main", action="store_true",
                            help="Sample the trusted clean main checkout once, without fetching or switching branches")
    parser.add_argument("--state", required=True, type=Path)
    for key in offline.DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"))
    offline.catalog_arguments(parser)
    if regression:
        parser.add_argument("--regression", nargs=2, required=True, metavar=("FILE", "SHA256"))
    for key in ("inputs", "limits", "peaks", "existing"):
        repeated = key == "existing"
        parser.add_argument("--" + key, nargs=2, metavar=("FILE", "SHA256"),
                            required=key == "inputs", action="append" if repeated else "store",
                            default=[] if repeated else None)
    parser.add_argument("--scratch-directory", type=Path)
    parser.add_argument("--scratch-free-bytes", type=int)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--build", action="store_true", help="Claim and build a new local event at most once")
    action.add_argument("--cache-only", type=int, metavar="TOTAL_CACHE_BYTES",
                        help="Check this update in the build cache without claiming the publication event")
    parser.add_argument("--resume", nargs=2, metavar=("FILE", "SHA256"),
                        help="With --build, finish the original interrupted event from its latest checkpoint")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    arguments(parser)
    args = parser.parse_args(argv)
    try:
        args.extend_catalog = offline.catalog_extensions(args, *args.inputs)
        main_release.validate(args)
        result = run(single.build.ROOT, args)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OSError, RuntimeError,
            subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return int(result["decision"] in {"hold", "deployment-review"})


if __name__ == "__main__":
    raise SystemExit(main())
