"""Restore the two RoboDojo source layouts offline, without importing upstream code."""

import argparse
from copy import copy
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from local_platform.robodojo import sources as native
from . import build_capability_image as build, ingest_image_materials as ingest, plan_image_updates as updates
from .image_materials import MaterialCatalog


BENCH = "bench-robodojo"
POLICY = "policy-pi05-robodojo"
ROOT = "robodojo-source"
ALIASES = {"third_party/IsaacLab": "robodojo-isaaclab-source", "third_party/curobo": "robodojo-curobo-source"}
POLICY_SPEC = updates.SPECS + "policy-robodojo-pi05/source.json"


def selection(read, role):
    doc = json.loads(read(updates.ROBODOJO_SOURCES))
    sources = doc["sources"]
    if (role not in {BENCH, POLICY} or doc["schema"] != "sim-platform-robodojo-git.v1"
            or [s.get("component") for s in sources] != [None, "XPolicyLab", *ALIASES]):
        raise ValueError("Expected the registered RoboDojo source set")
    for source in sources:
        name = source.get("component")
        destination = ROOT + ("/" + name if name else "")
        if (source["family"] != "robodojo" or source["destination"] != destination or "protocol" in source
                or source["checkout"] != ALIASES.get(name, destination)
                or source["paths"] != sorted(set(source["paths"]))):
            raise ValueError("Invalid RoboDojo checkout or source selection")
        build.native_source_record(source, read)
    if role == POLICY:
        # Native evaluation checks the policy sources even with a remote peer.
        # The policy process itself needs no simulator checkout.
        return [{**sources[0], "paths": [".gitignore", ".gitmodules", "LICENSE", "env_cfg"]}, sources[1]]
    return sources


def verify(materials, records, read, role):
    root = materials / "sources" / ROOT
    revisions = {r["component"] or ".": r["commit"] for r in records}
    spec = json.loads(read(POLICY_SPEC))
    if (set(spec["source_revisions"]) != {".", "XPolicyLab"} or not spec["files_sha256"]
            or not spec["source_revisions"].items() <= revisions.items()):
        raise ValueError("Policy registration differs from the selected Git revisions")
    for name, expected in spec["files_sha256"].items():
        path = root / build.source_path(name)
        if (not name.startswith(("env_cfg/", "XPolicyLab/")) or path != path.resolve() or not path.is_file()
                or sha256(path.read_bytes()).hexdigest() != expected):
            raise ValueError("Policy file differs from the registered source: " + name)
    result = {"role": role, "revisions": revisions, "policy_files": len(spec["files_sha256"])}
    if role == BENCH:
        verified = native.verify_sources(root)
        if verified["revisions"] != revisions:
            raise ValueError("Staged revisions differ from the native source contract")
        result.update(closures=verified["closures"], evaluation_shell_sha256=verified["evaluation_shell_sha256"])
    return result


def stage(sources, role, read, store, scratch, reserve, recover_from=None):
    if reserve < 0:
        raise ValueError("Set a nonnegative free space reserve")
    if recover_from is not None and (
        role != BENCH or recover_from != recover_from.resolve() or not recover_from.is_dir()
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
    result = verify(scratch, records, read, role)
    for name in pending:
        commit = result["revisions"][name.removeprefix(ROOT + "/")]
        repo = scratch / "sources" / name
        if build.git(repo, "rev-parse", "HEAD^{tree}") != store.packs[name, commit][1]:
            raise ValueError("Recovered Git tree differs from the archived commitment")
    return result, pending


def check(manifest, checksum, role, reserve, recover_from=None, scratch_root=None):
    revision = updates.revision(build.ROOT, "HEAD")

    @cache
    def read(path):
        raw = updates.git(build.ROOT, "cat-file", "blob", revision + ":" + path)
        if raw != (build.ROOT / path).read_bytes():
            raise ValueError("Source contract differs from the current commit")
        return raw

    sources = selection(read, role)
    # verify_sources loads these contracts from the project.
    if role == BENCH:
        read(updates.SPECS + "robodojo/tasks.json")
    base = MaterialCatalog(manifest, checksum, None)
    with tempfile.TemporaryDirectory(dir=base.root if recover_from is not None else scratch_root) as tmp:
        scratch = Path(tmp)
        store = MaterialCatalog(manifest, checksum, scratch)
        result, pending = stage(sources, role, read, store, scratch, reserve, recover_from)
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
    parser.add_argument("--role", choices=[BENCH, POLICY], required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scratch-root", type=Path)
    mode.add_argument("--recover-from", type=Path, help="Append only missing simulation packs from pinned local Git")
    args = parser.parse_args()
    try:
        result = check(args.material_catalog, args.catalog_sha256, args.role, args.min_free_bytes,
                       args.recover_from.absolute() if args.recover_from else None, args.scratch_root)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
