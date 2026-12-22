"""Optionally seal one completed main event and produce its local, unqualified site plan."""

from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

if __package__:
    from . import build_batch_progress, check_candidate_store as candidates, site_release_plan as plans
else:
    import build_batch_progress
    import check_candidate_store as candidates
    import site_release_plan as plans


evidence = plans.evidence
store = candidates.store
single = evidence.single


def arguments(parser):
    group = parser.add_argument_group("Optional local candidate sealing and site plan, with --build only")
    group.add_argument("--prepare-release", type=Path, metavar="LOCAL_OCI_STORE")
    for key in ("store-limits", "site", "accepted-values"):
        group.add_argument("--" + key, nargs=2, metavar=("FILE", "SHA256"))
    group.add_argument("--observed-sha256", help="Pinned readback of the currently accepted site")
    group.add_argument("--max-tar-bytes", type=int, help="Per-image expansion budget")
    group.add_argument("--store-min-free-bytes", type=int)


def validate(args):
    fields = (args.prepare_release, args.store_limits, args.site, args.accepted_values,
              args.observed_sha256, args.max_tar_bytes, args.store_min_free_bytes)
    if all(x is None for x in fields):
        return
    if (not args.build or any(x is None for x in fields)
            or args.max_tar_bytes < 1 or args.store_min_free_bytes < 0):
        raise ValueError("Use --build with a complete site plan request and explicit store budgets")
    root = store.directory(args.prepare_release)
    if any(p is not None and (root.is_relative_to(p) or p.is_relative_to(root))
           for p in (args.scratch_directory, Path(args.inputs[0]).absolute().parents[2],
                     args.state.parent / "main-events", getattr(args, "test_root", None))):
        raise ValueError("Keep the candidate store separate from scratch, materials and main event inputs")
    store.budget.read_limits(args.store_limits)


def write_new(path, raw):
    """Make a fully synced receipt visible once. A concurrent winner is never replaced."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=single.inventory.PENDING) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, path)
    build_batch_progress._sync(path.parent)


def _install(path, value):
    """Publish complete receipts once. Never repair or replace an earlier output on a retry."""
    raw = (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    if os.path.lexists(path):
        if single._read(path) != raw:
            raise ValueError("Conflicting prepared main release output")
    else:
        write_new(path, raw)
    return sha256(raw).hexdigest()


def local_receipts(request, work, batch):
    # A successful continuation has at least one verified prefix role which
    # was neither a caller-supplied receipt nor built in the final attempt.
    existing = dict(request["existing"])
    pending = batch["roles"].keys() - existing.keys()
    directory = work / ("resumed" if pending - set(batch["built"]) else "built")
    for role in sorted(pending):
        existing[role] = (str(directory / (role + ".json")), batch["roles"][role]["receipt_sha256"])
    return existing


def _receipts(args, request, work, batch, targets, limits):
    directory = work / "release"
    directory.mkdir(mode=0o700, exist_ok=True)
    store.directory(directory)
    rows, sealed, reused = [], [], []
    local_receipts_by_role = local_receipts(request, work, batch)
    for role in sorted(targets):
        name = role + ".json"
        row = batch["roles"][role]
        local_path = Path(local_receipts_by_role[role][0])
        local = evidence._read(local_path, row["receipt_sha256"])
        if (local["role"] != role or local["local_id"] != targets[role] or local["local_tag"] != row["tag"]
                or local["source_commit"] != args.commit):
            raise ValueError("Local image differs from the pinned main batch")
        path = directory / name
        if os.path.lexists(path):
            pin = sha256(single._read(path)).hexdigest()
            receipt = evidence._read(path, pin)
            reused.append(role)
        else:
            receipt = store.seal(args.prepare_release, local, args.max_tar_bytes, args.store_min_free_bytes,
                                 limits=limits)
            pin = _install(path, receipt)
            sealed.append(role)
        evidence._same(receipt, dict(local, schema="sim-platform-image-receipt.v1", local_oci=store.MARKER,
                                     manifest_digest=receipt["manifest_digest"]), "sealed main image " + role)
        rows.append((role, work / "staged" / name, local_path, path, pin))
    return rows, sealed, reused


def prepare(root, args, event, request, directory, work, result):
    """Called only after the normal event runner verified and committed a successful batch."""
    if result["decision"] not in {"built", "reuse"} or not args.build:
        raise ValueError("Expected an ordinary completed main build")
    archive = args.prepare_release
    limits = store.budget.read_limits(args.store_limits)
    settings = evidence._read(*args.site)
    plans.check_site(settings, args.state, event["rebuild"], values=evidence._read(*args.accepted_values))
    batch_pair = (work / "batch.json", result["batch_sha256"])
    batch = evidence._read(*batch_pair)
    evidence._batch(batch, event, evidence._read(*args.limits), args.limits[1])
    targets = evidence.capacity_targets(batch_pair, args.limits)
    revision = "r" + str(int(event["release_revision"][1:]) + 1)
    with single.serial(args.scratch_directory):
        plans.delivery.current_main(root, args.commit)
        state, pin = plans.delivery.accepted_ledger(args.state)
        if pin != event["state_sha256"] or plans.delivery.epoch(args.state.parent) != event["delivery_epoch"]:
            raise ValueError("Site changed before candidate preparation")
        plans.observation(state, args.state.parent, args.observed_sha256)
        inventory = store.inventory(archive, limits, targets=targets)
        if inventory["blockers"]:
            raise ValueError("Candidate batch exceeds store limits or needs review: " + ", ".join(inventory["blockers"]))
        rows, sealed, reused = _receipts(args, request, work, batch, targets, limits)
        # Re-read even resumed layouts. A configuration ID alone is never a distribution manifest.
        review = candidates.review(archive, [row[-2:] for row in rows], limit=args.max_tar_bytes, check_docker=True)
        if len(review["docker"]["matched"]) != len(targets):
            raise ValueError("Candidate images differ from the current build inventory")
        plan = plans.assemble(
            root, args.state, args.commit, revision, site=args.site, accepted_values=args.accepted_values,
            observed_sha256=args.observed_sha256, check_receipt=candidates.image_promotion.check_receipt,
            inputs=args.inputs, limits=args.limits, bases=request["bases"], extensions=args.extend_catalog,
            handoff=(directory / "handoff.json", result["handoff_sha256"]), batch=batch_pair,
            receipts=rows, main_completion=result["main_completion"])
        with plans.delivery.writer(args.state.parent):
            plans.check_source(root, args.state, plan)
            evidence._read(*args.site)
            evidence._read(*args.accepted_values)
            plans.observation(state, args.state.parent, args.observed_sha256)
            pin = _install(work / "release" / ("plan-" + revision + ".json"), plan)
    return dict(revision=revision, plan_sha256=pin, sealed=sealed, reused=reused,
                unique_layers=review["unique_layers"], unique_expanded_bytes=review["unique_expanded_bytes"],
                qualified=False, published=False, deployed=False)
