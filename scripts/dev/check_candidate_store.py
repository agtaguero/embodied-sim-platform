"""Read a group of sealed local images without pulling, loading, executing or removing images."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess

if __package__:
    from . import build_staged_image as staged, image_promotion, local_build_inventory as inventory
    from . import local_image_store as store, site_build_evidence
else:
    import build_staged_image as staged
    import image_promotion
    import local_build_inventory as inventory
    import local_image_store as store
    import site_build_evidence


def _stamp(path):
    data = store.ordinary(path).stat()
    return data.st_dev, data.st_ino, data.st_size, data.st_mtime_ns, data.st_ctime_ns


def _catalog(commit):
    updates = staged.updates
    return json.loads(updates.git(staged.build.ROOT, "cat-file", "blob", commit + ":" + updates.CATALOG))


def _group(root, receipts):
    images, objects, layers, catalogs = {}, {}, {}, {}
    for pair in receipts:
        receipt = staged.pinned(*pair)
        source = store.StoredImage(root, receipt)
        tag, image, commit = receipt["local_tag"], source.image, receipt["source_commit"]
        if tag in images:
            raise ValueError("Duplicate local build tag")
        if commit not in catalogs:
            catalogs[commit] = _catalog(commit)
        image_promotion.check_receipt(receipt, catalogs[commit])
        # Join by the shared object itself. Another file with the same name or length cannot count as shared.
        members = {**source.blobs, image.manifest: source.blobs[image.config].parent / image.manifest[7:]}
        for key, path in members.items():
            digest = key[7:]
            canonical = root / "blobs/sha256" / digest[:2] / digest
            stamp = _stamp(canonical)
            if _stamp(path) != stamp or objects.setdefault(canonical, stamp) != stamp:
                raise ValueError("Candidate object is detached from its shared blob or changed")
        for (_, digest), diff in zip(image.layers, image.diff_ids, strict=True):
            item = layers.setdefault(digest, {"diff_id": diff, "counts": Counter()})
            if item["diff_id"] != diff:
                raise ValueError("One compressed blob has conflicting diff IDs")
            item["counts"][tag] += 1
        images[tag] = dict(role=receipt["role"], source_commit=commit, receipt_sha256=pair[1],
                           manifest=image.manifest, config=image.config, layer_count=len(image.layers),
                           compressed_bytes=image.compressed_bytes)
    if not images:
        raise ValueError("Expected at least one sealed image")
    return images, objects, layers


def _verify(root, images, layers, limit):
    if type(limit) is not int or limit <= 0:
        raise ValueError("Use a positive per-image expansion limit")
    expanded = Counter()
    unique = 0
    for key, item in layers.items():
        counts = item["counts"]
        budget = min((limit - expanded[tag]) // n for tag, n in counts.items())
        path = root / "blobs/sha256" / key[:2] / key
        size = store.offline_oci.verify_layer(path, key, item["diff_id"], budget)
        unique += size
        for tag, count in counts.items():
            expanded[tag] += size * count
    for tag, size in expanded.items():
        images[tag]["expanded_bytes"] = size
    return unique


def coverage(images, objects):
    """Match by tag and config ID. A local tag alone conveys no publication or retirement authority."""
    index = {tag: key for key, row in objects.items() for tag in row["tags"]}
    groups = {"matched": [], "archive_only": [], "conflict": [], "unsealed": [], "checks": []}
    for tag, row in images.items():
        key = index.get(tag)
        if not key:
            groups["archive_only"].append(tag)
        elif (row["config"] != key or not objects[key]["expected_metadata"]
              or row["source_commit"] != objects[key]["revision"]):
            groups["conflict"].append(tag)
        else:
            groups["matched"].append(tag)
    for tag in sorted(index.keys() - images.keys()):
        match = inventory.TAG.fullmatch(tag.partition(":")[2])
        is_check = match and match[1].startswith("check-") and objects[index[tag]]["expected_metadata"]
        groups["checks" if is_check else "unsealed"].append(tag)
    return {
        **{k: sorted(v) for k, v in groups.items()},
        "objects_sha256": sha256(json.dumps(objects, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "local_references": sorted(key for key, row in objects.items() if row["container"] or row["other_aliases"]),
        "external_references_checked": False,
    }


def review(root, receipts, *, limit=None, check_docker=False):
    with store.budget.locked(root):
        return _review(root, receipts, limit=limit, check_docker=check_docker)


def _review(root, receipts, *, limit, check_docker):
    before = inventory.snapshot()["objects"] if check_docker else None
    images, objects, layers = _group(root, receipts)
    expanded = None
    if limit is not None:
        expanded = _verify(root, images, layers, limit)
        # No persistent stat cache. Recheck receipt, metadata and every alias after scanning shared bytes.
        after = _group(root, receipts)
        if (after[1:] != (objects, layers)
                or after[0] != {k: {x: y for x, y in v.items() if x != "expanded_bytes"} for k, v in images.items()}):
            raise ValueError("The candidate group changed during verification")
    docker = None
    if before is not None:
        if inventory.snapshot()["objects"] != before:
            raise ValueError("The local build inventory changed during review")
        docker = coverage(images, before)
    return dict(
        schema="sim-platform-local-store-check.v1", images=images, docker=docker,
        layer_references=sum(v["layer_count"] for v in images.values()), unique_layers=len(layers),
        referenced_compressed_bytes=sum(v["compressed_bytes"] for v in images.values()),
        unique_compressed_bytes=sum(objects[root / "blobs/sha256" / k[:2] / k][2] for k in layers),
        unique_expanded_bytes=expanded, layer_digests_checked=limit is not None, diff_ids_checked=limit is not None,
        loaded=False, deployed=False, deleted=False,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--receipt", nargs=2, action="append", metavar=("FILE", "SHA256"))
    scope.add_argument("--inventory", action="store_true", help="Count the entire store by layout and shared object")
    parser.add_argument("--limits", nargs=2, metavar=("FILE", "SHA256"), help="Pinned whole-store and role budgets")
    parser.add_argument("--verify-diff-ids", type=int, metavar="MAX_TAR_BYTES_PER_IMAGE")
    parser.add_argument("--check-docker", action="store_true", help="Compare with the local Docker inventory")
    parser.add_argument("--batch", nargs=2, metavar=("FILE", "SHA256"), help="Forecast minimum layouts for a completed local batch")
    parser.add_argument("--build-limits", nargs=2, metavar=("FILE", "SHA256"), help="Engine limits pinned by --batch")
    args = parser.parse_args(argv)
    try:
        if (args.batch or args.build_limits) and not (args.batch and args.build_limits and args.inventory and args.limits):
            parser.error("Batch sizing requires --inventory, --limits, --batch and --build-limits")
        if args.inventory:
            if args.check_docker or args.verify_diff_ids is not None:
                parser.error("Select receipts to verify layers or check Docker")
            targets = site_build_evidence.capacity_targets(args.batch, args.build_limits) if args.batch else None
            report = store.inventory(args.store, store.budget.read_limits(args.limits), targets=targets)
            if targets:
                report["batch"].update(batch_sha256=args.batch[1], build_limits_sha256=args.build_limits[1])
            report["limits_sha256"] = args.limits[1] if args.limits else None
            print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
            return int(bool(report["blockers"]))
        if args.limits:
            parser.error("--limits requires --inventory")
        result = review(args.store, args.receipt, limit=args.verify_diff_ids, check_docker=args.check_docker)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return int(bool(result["docker"] and (result["docker"]["unsealed"] or result["docker"]["conflict"])))


if __name__ == "__main__":
    raise SystemExit(main())
