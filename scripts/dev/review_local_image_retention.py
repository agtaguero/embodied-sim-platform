"""Compare pinned workstation reports offline. Optionally inspect live local Docker layer metadata."""

import argparse
from collections import defaultdict
import json
import re
import subprocess

if __package__:
    from . import check_candidate_store as candidates, local_build_inventory as inventory, local_check_archive, local_image_layers
else:
    import check_candidate_store as candidates
    import local_build_inventory as inventory
    import local_check_archive
    import local_image_layers


LIMITS = {"max_tags", "max_ids", "max_logical_bytes", "max_role_builds", "max_role_checks", "reserve_bytes"}


def _number(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError("Expected a valid count or byte quantity")
    return value


def _counts(objects, free, limits, omit=()):
    """Count project tags, distinct configs and apparent size. Never project additional free disk space."""
    roles, ids, tags, logical = {}, 0, 0, 0
    for key, row in objects.items():
        names = set(row["tags"]).difference(omit)
        if names:
            ids += 1
            logical += row["size"]
        for name in names:
            role, label = name[len(inventory.PREFIX):].split(":", 1)
            match = inventory.TAG.fullmatch(label)
            counts = roles.setdefault(role, dict(build=0, check=0, unknown=0, ids=set()))
            counts["ids"].add(key)
            counts["unknown" if not match else "build" if match[1] == "build" else "check"] += 1
            tags += 1
    over = []
    for role, row in roles.items():
        row["ids"] = len(row["ids"])
        for kind in ("build", "check"):
            if limits and row[kind] > limits[f"max_role_{kind}s"]:
                over.append(f"{role}:max_role_{kind}s")
    totals = dict(tags=tags, ids=ids, logical_bytes=logical)
    if limits:
        over.extend("max_" + k for k, v in totals.items() if v > limits["max_" + k])
        if free < limits["reserve_bytes"]:
            over.append("reserve_bytes")
    return dict(**totals, roles=roles, over_limits=sorted(over) if limits else None)


def _inventory(state, limits):
    if state["schema"] != "sim-platform-local-build-inventory.v1" or state["local_references_only"] is not True:
        raise ValueError("Expected a workstation build inventory")
    index = {}
    for key, row in state["objects"].items():
        names, revision = row["tags"], row["revision"]
        _number(row["size"], 1)
        _number(row["other_aliases"])
        if (not inventory.ID.fullmatch(key) or not isinstance(names, list) or not names
                or type(row["container"]) is not bool or type(row["expected_metadata"]) is not bool
                or (revision is not None and not re.fullmatch("[0-9a-f]{40}", revision))):
            raise ValueError("Invalid local configuration record")
        for tag in names:
            role, _, label = tag.removeprefix(inventory.PREFIX).partition(":")
            match = inventory.TAG.fullmatch(label)
            if (not tag.startswith(inventory.PREFIX) or not label or not inventory.ROLE.fullmatch(role)
                    or tag in index or (row["expected_metadata"]
                                        and not (match and revision and revision.startswith(match[2])))):
                raise ValueError("Duplicate or contradictory project tag")
            index[tag] = key
    before = _counts(state["objects"], _number(state["docker_free_bytes"]), limits)
    if (any(_number(state[k]) != before[k] for k in ("tags", "ids", "logical_bytes"))
            or any(type(n) is not int for row in state["roles"].values() for n in row.values())
            or state["roles"] != before["roles"]):
        raise ValueError("Inventory totals differ from the individual tags and configuration IDs")
    return index, before


def _archives(report):
    images = report["images"]
    checked = report["layer_digests_checked"]
    if (report["schema"] != "sim-platform-local-store-check.v1" or not images
            or type(checked) is not bool or report["diff_ids_checked"] is not checked
            or any(report[k] is not False for k in ("deleted", "loaded", "deployed"))):
        raise ValueError("Expected a read-only candidate store report")
    configs, manifests = {}, {}
    for tag, row in images.items():
        role, commit, config, manifest = (row[k] for k in ("role", "source_commit", "config", "manifest"))
        candidates.store.validate_identity(dict(local_tag=tag, role=role, source_commit=commit, local_id=config))
        if (not inventory.ID.fullmatch(manifest) or manifest == config
                or not re.fullmatch("[a-f0-9]{64}", row["receipt_sha256"])
                or manifests.setdefault(manifest, config) != config or configs.setdefault(config, commit) != commit):
            raise ValueError("Inconsistent sealed image identity")
        if checked:
            _number(row["expanded_bytes"], 1)
    for field, total, unique in (("layer_count", "layer_references", "unique_layers"),
                                 ("compressed_bytes", "referenced_compressed_bytes", "unique_compressed_bytes")):
        if (_number(report[total]) != sum(_number(r[field], 1) for r in images.values())
                or _number(report[unique], 1) > report[total]):
            raise ValueError("Inconsistent candidate layer totals")
    if checked:
        if _number(report["unique_expanded_bytes"], 1) > sum(r["expanded_bytes"] for r in images.values()):
            raise ValueError("Inconsistent expanded layer count")
    elif report["unique_expanded_bytes"] is not None or any("expanded_bytes" in r for r in images.values()):
        raise ValueError("Unexpected verification evidence in a metadata-only report")
    return manifests


def _protection(objects, index, images, manifests, joined, keep):
    holds = {key: set() for key in objects}
    for key, row in objects.items():
        if row["container"]:
            holds[key].add("container")
        if row["other_aliases"]:
            holds[key].add("other-aliases")
        if not row["expected_metadata"]:
            holds[key].add("unexpected-metadata")
    for kind in ("conflict", "unsealed"):
        for tag in joined[kind]:
            holds[index[tag]].add(kind)
            if tag in images and images[tag]["config"] in holds:
                holds[images[tag]["config"]].add(kind)
    unresolved = 0
    for ref in set(keep):
        # A tag involved in a conflict protects both identities. A distribution
        # digest can be resolved only through a supplied sealed record.
        keys = {index.get(ref), images.get(ref, {}).get("config"), manifests.get(ref)}
        if ref in objects or ref in manifests.values():
            keys.add(ref)
        keys.discard(None)
        if not keys:
            unresolved += 1
        for key in keys:
            holds.setdefault(key, set()).add("explicit-keep")
    return holds, unresolved


def _check_pairs(receipts, checks, matched, images, objects, index):
    """Join every local check and its matching archive by the full input fingerprint."""
    staged = candidates.staged
    expected = {}
    for (role, name, normal), tags in checks.items():
        for mode, tag in tags.items():
            expected[tag] = (role, normal, name, mode)
        if normal in matched:
            expected[normal] = (role, normal, None, None)
    pins, fingerprints, epochs = {}, {}, {}
    legacy = set()
    for path, pin in receipts:
        record = staged.pinned(path, pin)
        tag = record["local_tag"]
        if tag in pins or tag not in expected:
            raise ValueError("Duplicate or unrelated pair receipt")
        role, normal, name, mode = expected[tag]
        commit = record["source_commit"]
        ident = index[tag]
        if (record["local_id"] != ident or record["role"] != role
                or not re.fullmatch(r"[a-f0-9]{40}", commit) or objects[ident]["revision"] != commit
                or record.get("offline_materials") != {"platform": "linux/amd64", "run_network": "none"}
                or "base_images_checked" in record or "target_interpreter_checked" in record):
            raise ValueError("Pair receipt differs from the offline build or local inventory")
        if name is None:
            image = images[tag]
            if (pin != image["receipt_sha256"] or image["config"] != ident or image["source_commit"] != commit
                    or record["schema"] != "sim-platform-image-receipt.v1" or "build_check" in record
                    or record.get("manifest_digest") != image["manifest"]
                    or record.get("local_oci") != candidates.store.MARKER):
                raise ValueError("Build receipt differs from sealed coverage")
        else:
            check = record["build_check"]
            if commit not in epochs:
                epochs[commit] = int(staged.build.git(staged.build.ROOT, "show", "-s", "--format=%ct", commit))
            seconds = check.get("build_seconds")
            if (check.keys() != {"source_date_epoch", "layers_disabled", "namespace", "build_seconds"}
                    or check["namespace"] != name or check["layers_disabled"] is not (mode == "cold")
                    or type(check["source_date_epoch"]) is not int or check["source_date_epoch"] != epochs[commit]
                    or type(seconds) not in (int, float) or not 0 <= seconds < float("inf") or "local_oci" in record):
                raise ValueError("Check receipt does not match its namespace, mode or source")
            if record["schema"] == "sim-platform-image-receipt.v1" and record.get("manifest_digest") == ident:
                # Historical checks sometimes recorded the local config in this field. Never promote that ID.
                legacy.add(tag)
            elif record["schema"] != "sim-platform-local-image.v1" or "manifest_digest" in record:
                raise ValueError("Expected a local cache check, without a distribution identity")
        inputs = {k: v for k, v in record.items() if k not in staged.OUTPUTS | {"manifest_digest", "local_oci"}}
        if staged.expected_tag(staged.build.ROOT, inputs, name, mode == "cold") != tag:
            raise ValueError("Receipt inputs do not reproduce the local tag")
        fingerprint = staged.release.fingerprint(inputs)
        if fingerprints.setdefault(normal, fingerprint) != fingerprint:
            raise ValueError("Test and build receipts have different full input hashes")
        pins[tag] = pin
    if expected.keys() != pins.keys():
        raise ValueError("Supply all local checks and their matched sealed build receipts")
    builds = sum(k in matched for k in pins)
    return dict(checks=len(pins) - builds, matching_builds=builds, digests=pins,
                legacy_config_only=len(legacy), input_sha256=fingerprints), legacy


def _project_builds(state, before, after, limits, reserve):
    if limits is None:
        raise ValueError("Specify all six site limits to reserve new builds")
    peaks = {}
    for role, peak in reserve:
        if (not inventory.ROLE.fullmatch(role) or role in peaks or not isinstance(peak, str)
                or not re.fullmatch(r"[1-9][0-9]*", peak)):
            raise ValueError("Provide one positive peak in bytes per distinct role")
        peaks[role] = int(peak)

    def project(totals):
        # Held configurations, including any with unexpected metadata, remain in both cases.
        view = dict(state, **totals)
        count, size = len(peaks), sum(peaks.values())
        gaps = inventory.capacity_shortfall(view, limits, count, size)
        blocked = list(gaps)
        individual = {}
        for role, peak in peaks.items():
            reasons = inventory.role_blockers(view, role, "build", limits)
            individual[role] = sorted(reasons + inventory.capacity_blockers(view, limits, 1, peak))
            blocked.extend(f"{role}:{key}" for key in reasons)
            if "max_role_builds" in reasons:
                builds = totals["roles"].get(role, {}).get("build", 0)
                gaps[role + ":max_role_builds"] = builds + 1 - limits["max_role_builds"]
        projected = dict(tags=totals["tags"] + count, ids=totals["ids"] + count,
                         logical_bytes=totals["logical_bytes"] + size)
        return dict(reserved_bytes=size, projected=projected, shortfall=gaps, individual=individual,
                    blockers=sorted(blocked))

    return dict(peaks=peaks, before=project(before), after=project(after))


def review(state, report, *, limits=None, keep=(), inspect_layers=False, receipts=(), reserve=(), archives=()):
    """Retain every ordinary tag. Source dates do not establish build or publication order."""
    if limits is not None and (not isinstance(limits, dict) or limits.keys() != LIMITS
                               or any(type(n) is not int or n < 0 for n in limits.values())):
        raise ValueError("Supply all six workstation limits as nonnegative integers")
    objects, images = state["objects"], report["images"]
    index, before = _inventory(state, limits)
    manifests = _archives(report)
    joined = candidates.coverage(images, objects)
    holds, unresolved = _protection(objects, index, images, manifests, joined, keep)
    blockers = []
    if report["docker"] is not None and report["docker"] != joined:
        blockers.append("stale-coverage")
    if unresolved:
        blockers.append("unresolved-keep")

    statuses = {tag: kind for kind in ("matched", "unsealed", "archive_only", "conflict") for tag in joined[kind]}
    roles, checks = {}, defaultdict(dict)
    for tag in sorted(index.keys() | images.keys()):
        role, label = tag[len(inventory.PREFIX):].split(":", 1)
        row = roles.setdefault(role, dict(ordinary=[], pairs=[], unknown=[], order="unknown"))
        match = inventory.TAG.fullmatch(label)
        if not match:
            row["unknown"].append(tag)
        elif match[1] == "build":
            archive = images.get(tag, {})
            row["ordinary"].append(dict(tag=tag, local_id=index.get(tag), coverage=statuses[tag],
                                        source_commit=archive.get("source_commit"), receipt_sha256=archive.get("receipt_sha256"),
                                        config=archive.get("config"), manifest=archive.get("manifest")))
        else:
            # The builder uses the same date, commit prefix and staged-input
            # fingerprint for a normal build and its named cold/warm checks.
            name, mode = match[1].removeprefix("check-").rsplit("-", 1)
            normal = inventory.PREFIX + role + ":build" + label[len(match[1]):]
            checks[role, name, normal][mode] = tag

    verified = report["diff_ids_checked"]
    for row in roles.values():
        records = row["ordinary"]
        local = [r["local_id"] for r in records if r["local_id"]]
        sealed = {r["config"] for r in records if r["coverage"] in {"matched", "archive_only"}}
        row["duplicate_build_tags"] = len(local) - len(set(local))
        row["sealed_configs"] = len(sealed)
        row["verified_sealed_configs"] = len(sealed) if verified else 0
        row["minimum_gap"] = max(0, 2 - row["verified_sealed_configs"])

    evidence, legacy = None, set()
    receipts = tuple(receipts or ())
    if receipts:
        evidence, legacy = _check_pairs(receipts, checks, set(joined["matched"]), images, objects, index)
    if archives and not evidence:
        raise ValueError("Check archives require the pinned pair receipts")
    backups = local_check_archive.verify(archives, receipts, evidence["digests"]) if archives else None
    omit = set()
    for (role, name, normal), tags in sorted(checks.items()):
        ids = {index[tag] for tag in tags.values()}
        reasons = set(blockers).union(*(holds[key] for key in ids))
        if not inventory.ROLE.fullmatch(name) or any(len(tag.partition(":")[2]) > 128 for tag in tags.values()):
            reasons.add("unexpected-check-name")
        if legacy.intersection(tags.values()):
            reasons.add("legacy-config-only")
        if len(tags) != 2:
            reasons.add("incomplete-pair")
        if len(ids) != 1:
            reasons.add("different-configs")
        if statuses.get(normal) != "matched":
            reasons.add("no-matching-sealed-build")
        elif any(objects[key]["revision"] != images[normal]["source_commit"] for key in ids):
            reasons.add("different-source-commit")
        roles[role]["pairs"].append(dict(name=name, tags=tags, ids=sorted(ids), ordinary_tag=normal,
                                         held_by=sorted(reasons)))
        if not reasons:
            omit.update(tags.values())

    after = _counts(objects, state["docker_free_bytes"], limits, omit)
    simulation = dict(check_tags=len(omit), affected_ids=len({index[k] for k in omit}),
                      ids_without_project_tags=before["ids"] - after["ids"],
                      physical_bytes_reclaimable=None, after=after)
    if inspect_layers:
        simulation["layers"] = local_image_layers.inspect_simulation(state, omit)
    return dict(
        schema="sim-platform-local-image-retention-review.v1", read_only=True, deletion_authorized=False,
        external_references_checked=False, external_checks_required=["clusters", "rollback", "backups", "offline-users"],
        all_ordinary_tags_retained=True, minimum_ordinary_configs=2, unresolved_keep=unresolved,
        check_receipts_verified=evidence is not None, pair_receipts=evidence,
        check_archives=backups,
        docker_snapshot_compared=report["docker"] is not None,
        new_builds=_project_builds(state, before, after, limits, reserve) if reserve else None,
        coverage=joined, verification="layers-and-diff-ids" if verified else "metadata-only",
        holds={k: sorted(v) for k, v in holds.items() if v}, blockers=blockers, roles=roles, before=before, limits=limits,
        docker_free_bytes=state["docker_free_bytes"],
        simulation=simulation,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("inventory", "coverage", "limits"):
        parser.add_argument("--" + option, metavar=("FILE", "SHA256"), nargs=2, required=option != "limits")
    parser.add_argument("--keep", action="append", default=[], help="Protect a full local tag, configuration or manifest digest")
    parser.add_argument("--reserve-build", action="append", nargs=2, metavar=("ROLE", "PEAK_BYTES"),
                        help="Model a new ordinary configuration per role, individually and together")
    parser.add_argument("--pair-receipt", action="append", nargs=2, metavar=("FILE", "SHA256"),
                        help="Verify all cold/warm checks and their matching sealed builds, one pin per file")
    parser.add_argument("--inspect-layers", action="store_true", help="Read local layer chains and numeric history sizes")
    parser.add_argument("--check-archive", action="append", nargs=3, metavar=("FILE", "SHA256", "EXPANDED_BYTES"),
                        help="Read back Docker save check pairs (.tar or .tar.zst) without loading them")
    args = parser.parse_args(argv)
    try:
        read = candidates.staged.pinned
        result = review(read(*args.inventory), read(*args.coverage), keep=args.keep, inspect_layers=args.inspect_layers,
                        limits=read(*args.limits) if args.limits else None,
                        receipts=args.pair_receipt, reserve=args.reserve_build, archives=args.check_archive)
        result.update(inventory_sha256=args.inventory[1], coverage_sha256=args.coverage[1],
                      limits_sha256=args.limits[1] if args.limits else None)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    pending = result["new_builds"]
    return int(bool(result["blockers"] or result["before"]["over_limits"] or (pending and pending["before"]["blockers"])
                    or result["coverage"]["unsealed"] or result["coverage"]["conflict"]
                    or (result["check_archives"] and result["check_archives"]["missing_tags"])))


if __name__ == "__main__":
    raise SystemExit(main())
