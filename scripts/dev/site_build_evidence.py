"""Bind one finished local batch to a reviewed site event without querying Docker or a registry."""

from pathlib import Path
import re

if __package__:
    from . import build_staged_image as single, image_handoff, local_image_store as store, local_regression
    from .plan_image_release import fingerprint
else:
    import build_staged_image as single
    import image_handoff
    import local_image_store as store
    import local_regression
    from plan_image_release import fingerprint


LIMITS = {"max_ids", "max_tags", "max_logical_bytes", "max_role_builds", "max_role_checks", "reserve_bytes"}
COUNTERS = {"ids", "tags", "logical_bytes", "docker_free_bytes"}


def _read(path, checksum):
    if single.inventory.pending_receipt(path):
        raise ValueError("Unpublished build output cannot serve as site evidence")
    value = single.pinned(path, checksum)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object in the site evidence")
    return value


def _same(actual, expected, description):
    # JSON fingerprints distinguish false from 0 and preserve list order.
    if fingerprint(actual) != fingerprint(expected):
        raise ValueError("Inconsistent " + description)


def _counts(row, fields):
    if (not isinstance(row, dict) or row.keys() != fields
            or any(type(value) is not int or value < 0 for value in row.values())):
        raise ValueError("Expected complete nonnegative build counters and limits")


def _batch(report, event, limits, limit_hash):
    roles = report["roles"]
    built = report["built"]
    if (report["decision"] not in {"built", "reuse"} or not isinstance(roles, dict)
            or sorted(roles) != event["rebuild"] or not roles
            or not isinstance(built, list) or len(set(built)) != len(built) or set(built) - roles.keys()):
        raise ValueError("Expected one completed decision per selected site role")
    _counts(limits, LIMITS)
    prior = {r: i for i, r in enumerate(built, len(roles) - len(built))}
    reserved = 0
    reuse = None
    for role, item in roles.items():
        new = role in prior
        counts, peak = item["counters"], item["peak_bytes"]
        _counts(counts, COUNTERS)
        if (type(peak) is not int or peak <= 0 or counts["ids"] > counts["tags"]
                or counts["logical_bytes"] < counts["ids"] or not new and not counts["ids"]
                or not counts["ids"] and (counts["tags"] or counts["logical_bytes"])):
            raise ValueError("Invalid local build counters for " + role)
        if new:
            if counts["tags"] < prior[role]:
                raise ValueError("Build sequence is inconsistent with the observed tags")
            if not limits["max_role_builds"] or single.inventory.capacity_blockers(counts, limits, 1, peak):
                raise ValueError("Build evidence exceeds the pinned budget for " + role)
            reserved += peak
        elif reuse is not None and reuse != counts:
            raise ValueError("Reused roles must originate from the same preflight snapshot")
        else:
            reuse = counts
        _same(item, dict(
            schema="sim-platform-local-build-decision.v1", role=role, source_commit=event["source_commit"],
            tag=item["tag"], local_id=item["local_id"], staged_sha256=item["staged_sha256"],
            receipt_sha256=item["receipt_sha256"], limits_sha256=limit_hash, counters=counts, peak_bytes=peak,
            decision="built" if new else "reuse", blockers=[], built=new, verified=True, deployed=False,
        ), "local build decision for " + role)
    # The batch preflight snapshot is recorded on reused roles. New roles record their own later snapshots.
    if reuse and (reuse["tags"] < len(roles) - len(built)
                  or single.inventory.capacity_blockers(reuse, limits, len(built), reserved)):
        raise ValueError("Inconsistent aggregate preflight budget")
    _same(report, dict(
        schema="sim-platform-local-image-batch.v1", event_id=event["event_id"], source_commit=event["source_commit"],
        inputs_sha256=event["inputs_sha256"], limits_sha256=limit_hash, roles=roles, built=built,
        decision="built" if built else "reuse", blockers=[], deployed=False, additional_tags=len(built),
        reserved_bytes=reserved,
    ), "completed site batch")


def capacity_targets(batch, limits):
    """Read only the claimed configs for sizing. Release still requires independent selection and receipts."""
    report = _read(*batch)
    roles = report["roles"]
    if not isinstance(roles, dict) or not re.fullmatch("[a-f0-9]{40}", report["source_commit"]):
        raise ValueError("Expected a completed local image batch at a full commit")
    event = {key: report[key] for key in ("source_commit", "inputs_sha256", "event_id")}
    _batch(report, {**event, "rebuild": sorted(roles)}, _read(*limits), limits[1])
    for name, row in roles.items():
        tag = row["tag"].removeprefix(single.inventory.PREFIX + name + ":")
        match = single.inventory.TAG.fullmatch(tag)
        if (not single.inventory.ROLE.fullmatch(name) or not single.inventory.ID.fullmatch(row["local_id"])
                or tag == row["tag"] or not match or match[1] != "build" or match[2] != report["source_commit"][:12]
                or not all(re.fullmatch("[a-f0-9]{64}", value) for value in
                           (report["inputs_sha256"], row["staged_sha256"], row["receipt_sha256"]))):
            raise ValueError("Expected an ordinary local image and receipt per role")
    return {name: row["local_id"] for name, row in roles.items()}


def _pair(root, event, role, row, paths, inputs, extensions):
    staged_path, local_path, sealed_path, sealed_hash = paths
    staged = _read(staged_path, row["staged_sha256"])
    local = _read(local_path, row["receipt_sha256"])
    sealed = _read(sealed_path, sealed_hash)
    if (staged["role"] != role or staged["source_commit"] != event["source_commit"]
            or staged["base_images"] != event["roles"][role]["base_images"]
            or staged["material_catalog"]["sha256"] != event["catalog_sha256"]):
        raise ValueError("Wrong staged role, commit, base or catalog for " + role)
    # Recompute the materials and local OCI base bindings from the same committed recipe.
    single.inspect_stage(root, staged, inputs, extensions)
    tag = single.expected_tag(root, staged)
    if row["tag"] != tag:
        raise ValueError("Wrong normal build tag for " + role)
    _same(local, dict(single.staged_inputs(staged), schema="sim-platform-local-image.v1", local_id=row["local_id"], local_tag=tag),
          "ordinary local receipt for " + role)
    store.validate_identity(local)
    digest = sealed["manifest_digest"]
    if not single.inventory.ID.fullmatch(digest) or digest == local["local_id"]:
        raise ValueError("Expected a separate distribution manifest for " + role)
    _same(sealed, dict(local, schema="sim-platform-image-receipt.v1", manifest_digest=digest, local_oci=store.MARKER),
          "sealed receipt for " + role)
    return (staged, sealed), dict(staged_sha256=row["staged_sha256"], local_sha256=row["receipt_sha256"],
                                  sealed_sha256=sealed_hash)


def verify_batch(root, selection, *, batch, inputs, limits, receipts, extensions):
    """Match a complete batch against an independently selected initial set or accepted-site event."""
    report = _read(*batch)
    _batch(report, selection, _read(*limits), limits[1])
    sources = {}
    for role, *files in receipts:
        if role in sources or len(files) != 4:
            raise ValueError("Supply each role's three receipts and sealed file digest exactly once")
        sources[role] = files
    if sorted(sources) != selection["rebuild"]:
        raise ValueError("Site evidence must cover exactly the roles of the selection")
    pairs, pins = [], {}
    for role in sorted(sources):
        pair, pins[role] = _pair(root, selection, role, report["roles"][role], sources[role], inputs, extensions)
        pairs.append(pair)
    return pairs, pins


def main_claim(state_path, evidence):
    """Recheck the small main-event records before accepting an automatic site update."""
    event_id = evidence["event_id"]
    if not re.fullmatch("[0-9a-f]{64}", event_id):
        raise ValueError("Invalid site event identity")
    directory = Path(state_path).parent / "main-events" / event_id
    if not {"main_result_sha256", "regression_sha256"}.intersection(evidence):
        try:
            directory.lstat()
        except FileNotFoundError:
            # A manually prepared batch has no event runner. A copied handoff still belongs to its claim.
            return None
        raise ValueError("A claimed local event requires --main-completion from a successful build or replay")
    result = _read(directory / "result.json", evidence["main_result_sha256"])
    if result.get("decision") not in {"built", "reuse"}:
        raise ValueError("The local main event has no completed build")
    claim = _read(directory / "request.json", result["claim_sha256"])
    request = claim["request"]
    event = _read(directory / "handoff.json", evidence["handoff_sha256"])
    if (event["event_id"] != event_id or event["source_commit"] != evidence["source_commit"]
            or claim.keys() != {"request", "regression_sha256"} or claim["regression_sha256"] != evidence["regression_sha256"]
            or request["schema"] != "sim-platform-main-request.v1" or request["event_id"] != event_id
            or request["inputs"][1] != evidence["inputs_sha256"] or request["limits"][1] != evidence["limits_sha256"]):
        raise ValueError("Main build request differs from the site event or regression")
    _same(result, dict(decision=result["decision"], claim_sha256=result["claim_sha256"],
                       batch_sha256=evidence["batch_sha256"], staged_sha256=result["staged_sha256"],
                       handoff_sha256=evidence["handoff_sha256"]), "main event completion")
    _same(_read(directory / "staged.json", result["staged_sha256"]),
          dict(handoff_sha256=evidence["handoff_sha256"],
               receipts={role: row["staged_sha256"] for role, row in evidence["receipts"].items()}),
          "staged main event")
    return result["decision"], request["peak_bytes"]


def verify(root, commit, state_path, *, handoff, batch, inputs, limits, bases, receipts, extensions=(),
           observed_sha256=None, main_completion=None):
    """Return sorted (stage, sealed) pairs for assemble() and a path-free record of the pinned files.

    Receipts are (role, staged, local, sealed, sealed_sha256). Stage and local byte hashes come from
    the independently pinned batch. The publisher still has to verify OCI content and the live site.
    """
    try:
        extensions = tuple(extensions)
        event = _read(*handoff)
        if (observed_sha256 is not None and "applied_chart" in event
                and event["applied_chart"]["observed_sha256"] != observed_sha256):
            raise ValueError("Release inputs refer to a different chart readback")
        if (event["decision"] != "build" or event["source_commit"] != commit
                or event["inputs_sha256"] != inputs[1] or not re.fullmatch("[a-f0-9]{40}", commit)):
            raise ValueError("Expected the selected main build event and inputs")
        pairs, pins = verify_batch(root, event, batch=batch, inputs=inputs, limits=limits,
                                   receipts=receipts, extensions=extensions)
        # Re-read main, the accepted site and the complete handoff after the per-role work.
        current = image_handoff.review(root, commit, Path(state_path), Path(inputs[0]), inputs[1], bases,
                                       extensions=extensions)
        _same(event, current, "local main handoff")
        epoch = event["delivery_epoch"]
        if not re.fullmatch("[0-9a-f]{64}", epoch):
            raise ValueError("Invalid site delivery epoch")
        evidence = {k: event[k] for k in ("event_id", "source_commit", "site_sha256", "state_sha256", "release_revision",
                                          "inputs_sha256", "catalog_sha256")}
        evidence.update(delivery_epoch=epoch, batch_sha256=batch[1], limits_sha256=limits[1],
                        handoff_sha256=handoff[1], receipts=pins)
        if main_completion is not None:
            result_pin, receipt, regression_pin = main_completion
            evidence.update(main_result_sha256=result_pin, regression_sha256=regression_pin)
        claim = main_claim(state_path, evidence)
        if claim is not None:
            report = _read(*batch)
            _same(claim, (report["decision"], {role: r["peak_bytes"] for role, r in report["roles"].items()}),
                  "main event decision and peaks")
            local_regression.verify(root, commit, receipt, regression_pin)
        return pairs, evidence
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Missing or malformed site build evidence") from exc
