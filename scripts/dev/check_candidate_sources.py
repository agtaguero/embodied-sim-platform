"""Restore locked benchmark and policy source layouts offline, without importing upstream code."""

import argparse
from copy import copy
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from . import evaluation_sources
from . import build_capability_image as build, ingest_image_materials as ingest, plan_image_updates as updates
from .image_materials import MaterialCatalog


ROLES = updates.ROBODOJO_ROLES | set(updates.EVALUATION_SOURCES)


def contract(role):
    if role in updates.ROBODOJO_ROLES:
        # Only the RoboDojo contract parses Python package requirements.
        from . import robodojo_sources

        return robodojo_sources
    if role in updates.EVALUATION_SOURCES:
        return evaluation_sources
    raise ValueError("Unknown candidate role")


def registered_checkouts(sources, role, read, store, scratch, reserve, recover_from=None):
    """Validate the pinned Git packs and stage selected trees before any role-specific checks."""
    if reserve < 0:
        raise ValueError("Set a nonnegative free space reserve")
    if recover_from is not None and (
        role not in {"bench-robodojo", "bench-robotwin", "bench-robocasa"}
        or recover_from != recover_from.resolve() or not recover_from.is_dir()
    ):
        raise ValueError("Recover only from an ordinary local benchmark source directory")
    pending, selected, cached = {}, [], set()
    for source in sources:
        commit = build.native_source_record(source, read)[0]["commit"]
        alias, name = source["checkout"], source["destination"]
        if (alias, commit) not in store.packs:
            if alias == name or recover_from is None:
                raise ValueError("Missing registered source pack: " + alias)
            pending[name] = alias
            source = {**source, "checkout": name}
        if (source["checkout"], commit) not in store.packs:
            raise ValueError("Missing original checkout identity: " + name)
        cached.add(store.packs[source["checkout"], commit][0])
        selected.append(source)
    if shutil.disk_usage(scratch).free < reserve + 3 * sum(store.blob(h).stat().st_size for h in cached):
        raise ValueError("Insufficient capacity for Git packs")
    # Check the old packs too. A corrupt existing pin must never trigger a fallback.
    for source in selected:
        record = build.native_source_record(source, read)[0]
        store.repository(source["checkout"], record["commit"])
    reader = copy(store)
    reader.packs = {k: v for k, v in store.packs.items() if k[0] not in pending}
    records = build.stage_registered_sources(selected, read, recover_from, scratch, store=reader, min_free_bytes=reserve)
    commits = {record["destination"]: record["commit"] for record in records}
    for name in pending:
        commit = commits[name]
        repo = scratch / "sources" / name
        if build.git(repo, "rev-parse", "HEAD^{tree}") != store.packs[name, commit][1]:
            raise ValueError("Recovered Git tree differs from the archived commitment")
    return records, pending


def stage(sources, role, read, store, scratch, reserve, recover_from=None, *, repack_sha256=None):
    if (role == "bench-robocasa") != (repack_sha256 is not None):
        raise ValueError("Supply the independent OpenPI repack pin only for bench-robocasa")
    records, pending = registered_checkouts(sources, role, read, store, scratch, reserve, recover_from)
    if role == "bench-robocasa":
        if shutil.disk_usage(scratch).free < reserve + 16 * 1024**2:
            raise ValueError("Insufficient capacity for RoboCasa evaluator files")
        evaluator = evaluation_sources.evaluator(store.root, repack_sha256, scratch, read)
        result = evaluation_sources.verify(scratch, records, read, role, evaluator=evaluator)
    else:
        result = contract(role).verify(scratch, records, read, role)
    return result, pending


def check(manifest, checksum, role, reserve, recover_from=None, scratch_root=None, *, repack_sha256=None):
    revision = updates.revision(build.ROOT, "HEAD")

    @cache
    def read(path):
        raw = updates.git(build.ROOT, "cat-file", "blob", revision + ":" + path)
        if raw != (build.ROOT / path).read_bytes():
            raise ValueError("Source contract differs from the current commit")
        return raw

    sources = contract(role).selection(read, role)
    base = MaterialCatalog(manifest, checksum, None)
    with tempfile.TemporaryDirectory(dir=base.root if recover_from is not None else scratch_root) as tmp:
        scratch = Path(tmp)
        store = MaterialCatalog(manifest, checksum, scratch)
        result, pending = stage(sources, role, read, store, scratch, reserve, recover_from, repack_sha256=repack_sha256)
        result.update(source_commit=revision, catalog_sha256=checksum, image_built=False)
        if pending:
            items, objects = ingest.prior_inputs(store)
            raw = Path(manifest).read_bytes()
            if sha256(raw).hexdigest() != checksum:
                raise ValueError("Material catalog changed during source recovery")
            parent = json.loads(raw)
            if parent["items"] != items or parent["objects"] != objects:
                raise ValueError("Recovery requires an additive build catalog")
            staged = {}
            for name, alias in pending.items():
                repo = scratch / "sources" / name
                ingest.register_source_pack(repo, alias, build.git(repo, "rev-parse", "HEAD"), items, objects, staged)
            result["extension"] = ingest.publish_batch(
                store, scratch, revision, [role], items, objects, staged, set(), reserve
            )
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--role", choices=sorted(ROLES), required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--robocasa-repack-sha256")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scratch-root", type=Path)
    mode.add_argument("--recover-from", type=Path, help="Append only missing registered packs from pinned local Git")
    args = parser.parse_args()
    try:
        result = check(args.material_catalog, args.catalog_sha256, args.role, args.min_free_bytes,
                       args.recover_from.absolute() if args.recover_from else None, args.scratch_root,
                       repack_sha256=args.robocasa_repack_sha256)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
