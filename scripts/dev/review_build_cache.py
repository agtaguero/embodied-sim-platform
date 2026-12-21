"""Review pinned Buildx cache records offline. A match neither proves ownership nor authorizes removal."""

import argparse
from hashlib import sha256
import json
import re

if __package__:
    from . import build_staged_image as staged, local_build_inventory as inventory, review_local_image_retention as retention
else:
    import build_staged_image as staged
    import local_build_inventory as inventory
    import review_local_image_retention as retention


ID = re.compile("[a-z0-9]{25}")
FIELDS = {"ID", "Created at", "Mutable", "Reclaimable", "Shared", "Size", "Usage count", "Last used", "Type"}


def _du(pair, *, scope=False):
    raw = staged._read(pair[0])
    if sha256(raw).hexdigest() != pair[1]:
        raise ValueError("Buildx capture digest mismatch")
    body = raw.decode().rstrip("\n")
    total = None
    if not scope:
        body, _, footer = body.rpartition("\n\n")
        lines = footer.splitlines()
        if [line.partition(":")[0] for line in lines] != ["Shared", "Private", "Reclaimable", "Total"]:
            raise ValueError("Missing or unsupported full Buildx summary")
        inventory._cache_interval(lines[2].partition(":")[2])
        total = inventory._cache_bytes(lines)

    rows = {}
    if not body and (scope or total == 0):
        return rows, total
    # A command may contain blank lines. Only age text can vary between equivalent observations.
    for i, block in enumerate(re.split(r"\n\n(?=ID:)", body), 1):
        head, marker, tail = block.partition("\nDescription:")
        description, usage, rest = tail.partition("\nUsage count:")
        if not marker or not usage or not description.strip() or re.search(r"(?m)^[A-Za-z][\w .-]*:", description):
            raise ValueError(f"Missing or ambiguous Buildx description at record {i}")
        fields = [line.partition(":") for line in (head + usage + rest).splitlines()]
        row = {key: value.strip() for key, _, value in fields}
        unknown = row.keys() - FIELDS - {"Parent"}
        if unknown:
            label = min(unknown)
            safe = label if re.fullmatch("[A-Za-z][A-Za-z0-9 -]{0,40}", label) else "unrecognized"
            raise ValueError(f"Unsupported Buildx field {safe} at record {i}")
        if (len(fields) != len(row) or set(row) - {"Parent"} != FIELDS or not all(row.values())
                or not ID.fullmatch(row["ID"]) or row["ID"] in rows
                or ("Parent" in row and not ID.fullmatch(row["Parent"]))
                or any(row[key] not in ("true", "false") for key in ("Mutable", "Shared", "Reclaimable"))
                or not re.fullmatch("[0-9]+", row["Usage count"])):
            raise ValueError(f"Unknown, duplicate or invalid Buildx field or ID at record {i}")
        inventory._cache_interval(" " + row["Size"])
        del row["Last used"]
        row["Description"] = description.strip()
        rows[row["ID"]] = row
    if not scope:
        # Scoped views may legitimately omit ancestors. The full graph must be closed and acyclic.
        seen = set()
        for key in rows:
            chain = set()
            while key and key not in seen:
                if key in chain or key not in rows:
                    raise ValueError("Cycle or missing parent in the full Buildx capture")
                chain.add(key)
                key = rows[key].get("Parent")
            seen.update(chain)
    return rows, total


def _snapshot(pair):
    snapshot = staged.pinned(*pair)
    cache, managed = snapshot["cache"], snapshot["managed"]
    retention._inventory(managed, None)
    retention._number(managed["docker_device"])
    ids = managed["engine_ids"]
    if (not ids or ids != sorted(set(ids)) or not managed["objects"].keys() <= set(ids)
            or not all(inventory.ID.fullmatch(key) for key in ids)
            or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]*", cache["builder"])
            or not re.fullmatch("[0-9a-f]{64}", cache["image_rows_sha256"])
            or type(cache["same_filesystem"]) is not bool):
        raise ValueError("Invalid builder or engine inventory")
    retention._number(cache["image_rows"], max(1, len(ids)))
    for field in ("engine_free_bytes", "scratch_free_bytes", "cache_upper_bytes"):
        retention._number(cache[field])
    # Compare all local references and the engine device without treating disk usage as identity.
    del managed["docker_free_bytes"]
    return cache, managed


def review(before, full, scope, targets, *, after=None, after_full=None, keep=()):
    if (after is None) != (after_full is None):
        raise ValueError("Supply both the post-operation inventory and full cache capture")
    source = dict(before=before, full=full, scope=scope, targets=targets)
    sample, images = _snapshot(before)
    rows, total = _du(full)
    scoped, _ = _du(scope, scope=True)
    expected = staged.pinned(*targets)
    if not isinstance(expected, dict) or not expected:
        raise ValueError("Provide a nonempty, independently reviewed target map")
    for key, item in expected.items():
        if (not ID.fullmatch(key) or set(item) != {"owner", "rec"} or item["rec"]["ID"] != key
                or not isinstance(item["owner"], str) or not item["owner"].strip() or not item["owner"].isprintable()):
            raise ValueError("Missing ownership or inconsistent pinned target ID")
    selected = set(expected)
    if any(not ID.fullmatch(key) for key in keep):
        raise ValueError("Invalid protected ID")
    parents = {row["Parent"] for row in rows.values() if "Parent" in row}
    common = selected & rows.keys()
    issues = {
        "target-mismatch": [key for key in selected if expected[key]["rec"] != rows.get(key)],
        "scope-mismatch": [key for key in selected | scoped.keys()
                           if key not in selected or scoped.get(key) != expected[key]["rec"]],
        "protected-target": selected.intersection(keep),
        "unknown-protected": set(keep) - rows.keys(),
        "retained-child": [key for key in rows.keys() - selected if rows[key].get("Parent") in selected],
        "shared": [key for key in common if rows[key]["Shared"] != "false"],
        "not-reclaimable": [key for key in common if rows[key]["Reclaimable"] != "true"],
        "wrong-type": [key for key in common if rows[key]["Type"] != "regular"],
        "mutable-parent": [key for key in common & parents if rows[key]["Mutable"] == "true"],
    }
    problems = {reason: sorted(keys) for reason, keys in issues.items() if keys}
    blockers = list(problems)
    if total != sample["cache_upper_bytes"]:
        blockers.append("before-cache-mismatch")
    result = dict(schema="sim-platform-build-cache-review.v1", read_only=True, delete_authorized=False,
                  ownership_verified=False, live_state_checked=False,
                  external_references_checked=False, physical_bytes_reclaimable=None,
                  before=dict(records=len(rows), cache_upper_bytes=total), target_count=len(selected),
                  candidates_sha256=sha256("\n".join(sorted(selected)).encode()).hexdigest(),
                  issues=problems)
    if after is not None:
        source.update(after=after, after_full=after_full)
        current, live = _snapshot(after)
        remaining, limit = _du(after_full)
        removed = rows.keys() - remaining.keys()
        changes = dict(removed=sorted(removed), extra=sorted(removed - selected),
                       unremoved=sorted(selected & remaining.keys()), new=sorted(remaining.keys() - rows.keys()),
                       changed=sorted(key for key in rows.keys() & remaining.keys() if rows[key] != remaining[key]))
        blockers.extend(key for key in ("extra", "unremoved", "new", "changed") if changes[key])
        drift = staged._cache_drift(sample, current)
        blockers.extend(drift)
        if images != live or sample["same_filesystem"] != current["same_filesystem"]:
            blockers.append("engine-inventory-changed")
        if limit != current["cache_upper_bytes"]:
            blockers.append("after-cache-mismatch")
        result.update(changes=changes, image_rows_unchanged="engine-images-changed" not in drift,
                      after=dict(records=len(remaining), cache_upper_bytes=limit))
    return dict(result, blockers=sorted(blockers), inputs_sha256={key: pair[1] for key, pair in source.items()},
                decision="hold" if blockers else "verified" if after else "reviewed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name, help_text in (
        ("before", "Original managed and cache inventory"), ("full", "Original full verbose usage with totals"),
        ("scope", "Filtered verbose usage without totals"), ("targets", "Reviewed ID to {owner, rec} map"),
        ("after", "Subsequent managed and cache inventory"), ("after-full", "Subsequent full verbose usage with totals"),
    ):
        parser.add_argument("--" + name, nargs=2, metavar=("FILE", "SHA256"), required=not name.startswith("after"),
                            help=help_text + " (absolute regular file, max 8 MiB)")
    parser.add_argument("--keep", action="append", default=[], metavar="ID", help="Require a protected cache ID")
    args = parser.parse_args(argv)
    try:
        result = review(**vars(args))
    except (KeyError, TypeError, ValueError, OSError, AttributeError, RecursionError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(bool(result["blockers"]))


if __name__ == "__main__":
    raise SystemExit(main())
