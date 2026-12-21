"""Identify new local native test images against a pinned pre-load inventory. Read only."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from . import build_native_candidate as native, build_staged_image as staged
from . import local_build_inventory as inventory, review_local_image_retention as retention


RECEIPT = {
    "schema", "loaded", "release_eligible", "role", "target", "source_commit", "review_sha256",
    "limits_sha256", "peak_bytes", "cache_limit_bytes", "local_tag", "local_id", "before", "after",
}
ROW_FORMAT = "{{.ID}}|{{.Repository}}|{{.Tag}}"


def _identity(sample):
    """Compare the image set and builder, allowing free space and cache usage to fluctuate."""
    for key in ("engine_free_bytes", "scratch_free_bytes", "cache_upper_bytes"):
        retention._number(sample[key])
    if (type(sample["same_filesystem"]) is not bool or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]*", sample["builder"])
            or not re.fullmatch("[a-f0-9]{64}", sample["image_rows_sha256"])):
        raise ValueError("Invalid builder inventory")
    return (sample["builder"], sample["same_filesystem"], retention._number(sample["image_rows"], 1),
            sample["image_rows_sha256"])


def _receipts(before, cache, commit, verified):
    if not verified or not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("Specify the full build commit and at least one verified load")
    revision, date = staged.build.git(staged.build.ROOT, "show", "-s", "--format=%H %cs", commit).split()
    if revision != commit:
        raise ValueError("Build commit unavailable")
    roles, ids = set(before["roles"]), set(before["engine_ids"])
    previous = _identity(cache)
    records = []
    for path, pin in verified:
        item = staged.pinned(path, pin)
        if (inventory.pending_receipt(path) or item.keys() != RECEIPT
                or item["schema"] != "sim-platform-native-candidate.v1"
                or item["loaded"] is not True or item["release_eligible"] is not False
                or item["source_commit"] != commit):
            raise ValueError("Expected a verified native test load for this commit")
        role, ident = item["role"], item["local_id"]
        if (role not in native.TARGETS or item["target"] != native.TARGETS[role]
                or role in roles or not inventory.ID.fullmatch(ident) or ident in ids):
            raise ValueError("Unrecognized, pre-existing or repeated role or image ID")
        for key in ("review_sha256", "limits_sha256"):
            if not re.fullmatch("[a-f0-9]{64}", item[key]):
                raise ValueError("Invalid native load input digest")
        label = staged.build.result_label(commit, date.replace("-", ""), item["review_sha256"])
        if item["local_tag"] != inventory.PREFIX + role + ":" + label:
            raise ValueError("Native tag differs from the reviewed build")
        start, end = _identity(item["before"]), _identity(item["after"])
        if start != previous or end[:2] != start[:2] or end[2] != start[2] + 1:
            raise ValueError("Nonconsecutive load receipts or changed builder")
        peak = retention._number(item["peak_bytes"], 1)
        budget = retention._number(item["cache_limit_bytes"], 1)
        if not item["after"]["cache_upper_bytes"] <= item["before"]["cache_upper_bytes"] + peak <= budget:
            raise ValueError("Inconsistent cache budget in verified load")
        records.append(item)
        roles.add(role)
        ids.add(ident)
        previous = end
    return records


def _check_rows(state, rows):
    """Include non-project tags and untagged engine IDs when matching the independent snapshots."""
    expected, _ = retention._inventory(state, None)
    retention._number(state["docker_device"])
    if len(set(rows)) != len(rows):
        raise ValueError("Duplicate engine image row")
    ids, tags, aliases = set(), {}, Counter()
    for row in rows:
        ident, repo, label = row.split("|")
        if not inventory.ID.fullmatch(ident) or not repo or not label:
            raise ValueError("Invalid local image row")
        ids.add(ident)
        if label != "<none>":
            tag = repo + ":" + label
            if tag in tags:
                raise ValueError("Ambiguous local image tag")
            tags[tag] = ident
            if not tag.startswith(inventory.PREFIX):
                aliases[ident] += 1
    if (state["engine_ids"] != sorted(ids)
            or {k: v for k, v in tags.items() if k.startswith(inventory.PREFIX)} != expected
            or any(row["other_aliases"] != aliases[key] for key, row in state["objects"].items())):
        raise ValueError("Image IDs, tags or aliases differ from the inventory")


def _match(rows, sample):
    # Reproduce local_build_inventory.cache_snapshot's sorted, newline-terminated image list.
    digest = sha256("".join(row + "\n" for row in sorted(rows)).encode()).hexdigest()
    if len(rows) != sample["image_rows"] or digest != sample["image_rows_sha256"]:
        raise ValueError("Full image list differs from the recorded load sequence")


def _compare(before, cache, records, live, rows):
    new = {item["local_id"] for item in records}
    original = [row for row in rows if row.partition("|")[0] not in new]
    _check_rows(before, original)
    _check_rows(live, rows)
    _match(original, cache)
    unchanged = {k: v for k, v in live["objects"].items() if k not in new}
    if before["docker_device"] != live["docker_device"] or unchanged != before["objects"]:
        raise ValueError("Docker storage or pre-existing project images changed")
    for item in records:
        ident, tag = item["local_id"], item["local_tag"]
        row = live["objects"].get(ident)
        if (not row or row["tags"] != [tag] or row["container"] or row["other_aliases"]
                or not row["expected_metadata"] or row["revision"] != item["source_commit"]
                or row["size"] > item["peak_bytes"]):
            raise ValueError("Missing, referenced or changed native test image")
        original.append(ident + "|" + tag.replace(":", "|"))
        _match(original, item["after"])
    if sorted(original) != sorted(rows):
        raise ValueError("Unexpected image rows outside the verified loads")


def review(before_pair, cache_pair, commit, verified, scratch):
    before = staged.pinned(*before_pair)
    cache = staged.pinned(*cache_pair)
    records = _receipts(before, cache, commit, verified)
    with staged.serial(scratch):
        # The build lock coordinates participating tools only. Bracket the full row read with live observations.
        first = inventory.snapshot()
        rows = inventory.docker("image", "ls", "-a", "--no-trunc", "--format", ROW_FORMAT)
        current = inventory.cache_snapshot(scratch)
        live = inventory.snapshot()
        if (first != dict(live, docker_free_bytes=first["docker_free_bytes"])
                or _identity(current) != _identity(records[-1]["after"])):
            raise ValueError("Live image inventory changed during or after the recorded loads")
        _match(rows, current)
        _compare(before, cache, records, live, rows)
    candidates = [dict(role=item["role"], local_tag=item["local_tag"], local_id=item["local_id"],
                       verified_sha256=pin) for item, (_, pin) in zip(records, verified, strict=True)]
    return dict(schema="sim-platform-native-candidate-review.v1", read_only=True, deletion_authorized=False,
                release_eligible=False, external_references_checked=False, source_commit=commit,
                before_sha256=before_pair[1], before_cache_sha256=cache_pair[1], builder=current["builder"],
                image_rows=current["image_rows"], image_rows_sha256=current["image_rows_sha256"],
                engine_id_count=len(live["engine_ids"]), candidates=candidates)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--before", nargs=2, required=True, metavar=("INVENTORY", "SHA256"))
    parser.add_argument("--before-cache", nargs=2, required=True, metavar=("CACHE_SNAPSHOT", "SHA256"))
    parser.add_argument("--commit", required=True, help="Full local Git commit used for every test load")
    parser.add_argument("--verified", nargs=2, action="append", required=True, metavar=("FILE", "SHA256"),
                        help="Repeat in load order, supplying the independently pinned verified.json each time")
    parser.add_argument("--scratch-directory", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = review(args.before, args.before_cache, args.commit, args.verified, args.scratch_directory)
    except (OSError, KeyError, TypeError, AttributeError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
