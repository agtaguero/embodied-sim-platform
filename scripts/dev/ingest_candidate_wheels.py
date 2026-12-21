"""Check downloaded PyPI wheels against their original plan. Append a new local batch only on request."""

import argparse
import base64
import csv
import hashlib
from io import TextIOWrapper
import json
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile
from zipfile import BadZipFile, ZipFile
import zlib

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from . import fetch_candidate_wheels as fetch, ingest_image_materials as materials
from . import plan_candidate_materials as plans
from .check_candidate_wheels import wheel_metadata
from .check_offline_build import extended_catalog
from .image_materials import MaterialCatalog


def contents(archive, size):
    files = {}
    expanded = 0
    directories = set()
    for entry in archive.infolist():
        name = entry.filename.removesuffix("/")
        kind = stat.S_IFMT(entry.external_attr >> 16)
        expanded += entry.file_size
        if (entry.orig_filename != entry.filename or entry.flag_bits & 1 or "\\" in name
                or len(name) > 4096 or name.count("/") > 128 or any(p in {"", ".", ".."} for p in name.split("/"))
                or name in files or name in directories
                or expanded > min(5 * 2**30, 256 * size + 16 * 2**20)
                or len(files) + len(directories) >= 200_000):
            raise ValueError("Invalid, duplicate or oversized wheel member")
        if entry.is_dir():
            if kind not in {0, stat.S_IFDIR} or entry.file_size:
                raise ValueError("Invalid wheel directory")
            directories.add(name)
        elif kind in {0, stat.S_IFREG}:
            files[name] = entry
        else:
            raise ValueError("Unexpected wheel member type")
    for name in files.keys() | directories:
        if any(parent.as_posix() in files for parent in Path(name).parents):
            raise ValueError("Wheel uses a file as a parent directory")
    return files, expanded


def verify_records(path, filename):
    """Stream each listed member once. Never extract or execute an archive."""
    wheel_metadata(filename, path)
    distribution, version, _, _ = parse_wheel_filename(filename)
    with ZipFile(path) as archive:
        files, expanded = contents(archive, path.stat().st_size)
        folders = {name.split("/")[0] for name in files if name.split("/")[0].endswith(".dist-info")}
        if len(folders) != 1:
            raise ValueError("Expected a single wheel metadata directory")
        folder = folders.pop()
        name, _, release = folder.removesuffix(".dist-info").rpartition("-")
        record = folder + "/RECORD"
        if (canonicalize_name(name) != distribution or Version(release) != version
                or not {record, folder + "/METADATA", folder + "/WHEEL"} <= files.keys()
                or files[record].file_size > 64 * 2**20):
            raise ValueError("Invalid wheel metadata directory or RECORD")
        remaining = set(files)
        with archive.open(record) as raw, TextIOWrapper(raw, encoding="utf-8", newline="") as table:
            for member, checksum, length in csv.reader(table, strict=True):
                if member not in remaining:
                    raise ValueError("Duplicate or unknown RECORD member")
                remaining.remove(member)
                if member == record:
                    if checksum or length:
                        raise ValueError("Expected an unhashed RECORD self-entry")
                    continue
                algo, _, expected = checksum.partition("=")
                if algo not in {"sha256", "sha384", "sha512"} or length != str(files[member].file_size):
                    raise ValueError("Invalid RECORD hash or size")
                digest = hashlib.new(algo)
                with archive.open(member) as source:
                    for block in iter(lambda: source.read(2**20), b""):
                        digest.update(block)
                actual = base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")
                if actual != expected:
                    raise ValueError("Wheel RECORD digest mismatch")
        if remaining:
            raise ValueError("Incomplete wheel RECORD")
    return {"payloads": len(files) - 1, "expanded_bytes": expanded}


def ingest(args):
    plan = json.loads(fetch.reviewed(Path(args.plan[0]), args.plan[1]))
    approval = args.approval[1]
    rows = fetch.approved_rows(plan, fetch.reviewed(Path(args.approval[0]), approval))
    original = args.material_catalog.absolute()
    with fetch.reserve(args.stage), tempfile.TemporaryDirectory() as workspace:
        base = MaterialCatalog(original, plan["catalog_sha256"], workspace)
        expected = plans.resolve(base, plan["source_commit"], list(plan["roles"]), args.release_inventory,
                                 plan["inventory_sha256"], plan["fork_repack_sha256"])
        if materials.encode(expected) != materials.encode(plan):
            raise ValueError("Original plan differs from committed inputs or the pinned listing")
        manifest, parent, chain = extended_catalog(original, base, args.extension)
        pending, archived = fetch.pending(args.stage, rows, approval, catalog=parent if args.reuse_archived else None)
        missing = {r["sha256"]: r["bytes"] for r in pending}
        selected = {row["sha256"] for row in rows}
        result = {"plan_sha256": args.plan[1], "approved_sha256": approval, "catalog_chain": chain,
                  "source_commit": plan["source_commit"], "approved": len(rows), "missing": len(missing),
                  "roles": sorted({r for entry in plan["files"] if entry["sha256"] in selected for r in entry["roles"]}),
                  "pending_bytes": sum(missing.values()), "verified": {}, "reused": 0, "from_catalog": len(archived),
                  "append_bytes": 0, "extension": None, "installed": False, "built": False}
        additions = []
        for row in rows:
            if row["sha256"] in missing:
                continue
            name, pin = row["filename"], row["sha256"]
            path = archived.get(name, args.stage / name)
            # pending() already checked the complete catalog object when no staged copy exists.
            if name in archived:
                materials.wheel_tags(name, path)
                result["reused"] += 1
            elif materials.available(parent, name, pin, True, row["bytes"]):
                result["reused"] += 1
            else:
                materials.wheel_tags(name, path)
                result["append_bytes"] += row["bytes"]
                additions.append(row)
            result["verified"][pin] = verify_records(path, name)
        if args.append_bytes is not None:
            if (missing or args.append_bytes != result["append_bytes"] or args.min_free_bytes is None
                    or args.min_free_bytes < 0):
                raise ValueError("Require a complete batch, exact new byte count and free space reserve")
            if additions:
                result["extension"] = append(manifest, parent, result, args.stage, additions, args.min_free_bytes)
        return result


def append(manifest, parent, review, directory, additions, reserve):
    """Recheck source bytes during staging and read back the exact additive extension."""
    if shutil.disk_usage(parent.root).free < reserve + review["append_bytes"]:
        raise ValueError("Insufficient capacity to stage the selected wheels")
    original = json.loads(fetch.reviewed(manifest, parent.checksum))
    items, objects = materials.prior_inputs(parent)
    if any(materials.encode(original[k]) != materials.encode(data)
           for k, data in (("items", items), ("objects", objects))):
        raise ValueError("Refusing to drop or rewrite parent entries")
    staged = {}
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=parent.root) as scratch:
        temp = Path(scratch)
        for row in additions:
            name, pin = row["filename"], row["sha256"]
            path = directory / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != row["bytes"] or pin in objects:
                raise ValueError("Changed file or conflicting parent object")
            target = temp / pin
            entry, obj = materials.stage(path, target, {("wheel", pin): ({name}, row["bytes"])}, info)
            staged[pin] = target
            items["wheel:sha256:" + pin] = entry
            objects[pin] = obj
        fetch.reviewed(manifest, parent.checksum)
        result = materials.publish_batch(parent, temp, review["source_commit"], review["roles"], items,
                                         objects, staged, set(), reserve)
    target = parent.root / "manifests" / result["batch"] / "catalog.json"
    _, current, _ = extended_catalog(manifest, parent, [(target, result["catalog_sha256"])])
    for row in additions:
        if not materials.available(current, row["filename"], row["sha256"], True, row["bytes"]):
            raise ValueError("New catalog did not retain a wheel")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--approval", nargs=2, required=True, metavar=("CSV", "SHA256"))
    parser.add_argument("--material-catalog", type=Path, required=True, help="Original catalog used by the plan")
    parser.add_argument("--release-inventory", type=Path, required=True)
    parser.add_argument("--extension", action="append", nargs=2, default=[], metavar=("FILE", "SHA256"))
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--reuse-archived", action="store_true",
                        help="Read archived wheels from the last verified catalog using original stage receipts")
    parser.add_argument("--append-bytes", type=int, help="Write only this exact amount of new catalog input")
    parser.add_argument("--min-free-bytes", type=int)
    args = parser.parse_args(argv)
    try:
        result = ingest(args)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, EOFError, csv.Error, BadZipFile,
            NotImplementedError, subprocess.CalledProcessError, tarfile.TarError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(bool(result["missing"]))


if __name__ == "__main__":
    raise SystemExit(main())
