"""Check pinned distribution archives. Append a new local batch only on request."""

import argparse
import base64
import csv
from email.parser import BytesParser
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


# The pinned Isaac Sim 5.1 Kit cache expands beyond the general limit. The intake path
# passes its digest only after pending() has verified the full wheel against the approval.
KIT_CACHE = "82c0c43a4a8a62a37c82a6c32a489be6ac2fb52baf17041dcccb80295d94721f"
KIT_BYTES = (3_021_340_845, 6_054_914_094)


def contents(archive, size, *, verified_pin=None):
    kit = verified_pin == KIT_CACHE
    if kit and size != KIT_BYTES[0]:
        raise ValueError("Kit wheel length differs from the locked distribution")
    limit = KIT_BYTES[1] if kit else 5 * 2**30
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
                or expanded > min(limit, 256 * size + 16 * 2**20)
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
    if kit and expanded != limit:
        raise ValueError("Kit wheel expanded size differs from the reviewed archive")
    return files, expanded


def verify_records(path, filename, *, hex_record=False, native_linux=False, verified_pin=None):
    """Stream each listed member once. Never extract or execute an archive."""
    wheel_metadata(filename, path)
    distribution, version, _, _ = parse_wheel_filename(filename)
    with ZipFile(path) as archive:
        files, expanded = contents(archive, path.stat().st_size, verified_pin=verified_pin)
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
        if native_linux:
            info = files[folder + "/WHEEL"]
            if info.file_size > 128 * 1024:
                raise ValueError("Oversized WHEEL metadata")
            meta = BytesParser().parsebytes(archive.read(info), headersonly=True)
            tag = filename.removesuffix(".whl").split("-", 2)[2]
            if meta.get_all("Tag") != [tag] or meta.get_all("Root-Is-Purelib") != ["false"]:
                raise ValueError("Expected one matching native Linux WHEEL tag")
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
                if hex_record:
                    if algo != "sha256":
                        raise ValueError("Expected a SHA-256 hex RECORD")
                    actual = digest.hexdigest()
                if actual != expected:
                    raise ValueError("Wheel RECORD digest mismatch")
        if remaining:
            raise ValueError("Incomplete wheel RECORD")
    result = {"payloads": len(files) - 1, "expanded_bytes": expanded}
    if hex_record:
        result["record_encoding"] = "hex-sha256"
    return result


def reviewed_names(rows, native, hex_record):
    by_pin = {r["sha256"]: r["filename"] for r in rows}
    if (len(set(native)) != len(native) or len(set(hex_record)) != len(hex_record)
            or (set(native) | set(hex_record)) - by_pin.keys()):
        raise ValueError("Review overrides must identify unique approved digests")
    aliases = {by_pin[pin]: materials.native_linux_name(by_pin[pin]) for pin in native}
    if len({aliases.get(name, name) for name in by_pin.values()}) != len(rows):
        raise ValueError("Conflicting original and local wheel names")
    return aliases


def verify_source(path, entry):
    """Check the locked package identity, archive boundaries and build metadata without running setup.py."""
    from . import sdist_products

    with path.open("rb") as stream:
        profile = sdist_products.source_profile(entry, stream.read(sdist_products.SOURCE_LIMIT + 1))
    return {key: profile[key] for key in ("name", "version", "source_sha256", "wheel")}


def ingest(args):
    plan = json.loads(fetch.reviewed(Path(args.plan[0]), args.plan[1]))
    approval = args.approval[1]
    kind, sizes = fetch.source_options(args)
    rows = fetch.approved_rows(plan, fetch.reviewed(Path(args.approval[0]), approval), kind, sizes)
    if kind == "sdist" and (args.native_linux_sha256 or args.hex_record_sha256):
        raise ValueError("Wheel metadata options do not apply to source archives")
    names = reviewed_names(rows, args.native_linux_sha256, args.hex_record_sha256)
    entries = {r["sha256"]: r for r in plan["files"]}
    original = args.material_catalog.absolute()
    with fetch.reserve(args.stage), tempfile.TemporaryDirectory() as workspace:
        base = MaterialCatalog(original, plan["catalog_sha256"], workspace)
        expected = plans.resolve(base, plan["source_commit"], list(plan["roles"]), args.release_inventory,
                                 plan["inventory_sha256"], plan["fork_repack_sha256"])
        if materials.encode(expected) != materials.encode(plan):
            raise ValueError("Original plan differs from committed inputs or the pinned listing")
        manifest, parent, chain = extended_catalog(original, base, args.extension)
        pending, archived = fetch.pending(args.stage, rows, approval, catalog=parent if args.reuse_archived else None,
                                          catalog_names=names)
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
            original_name, pin = row["filename"], row["sha256"]
            name = names.get(original_name, original_name)
            path = archived.get(original_name, args.stage / original_name)
            if original_name in archived or materials.available(parent, name, pin, True, row["bytes"]):
                result["reused"] += 1
            else:
                result["append_bytes"] += row["bytes"]
                additions.append({**row, "catalog_filename": name})
            if kind == "sdist":
                info = verify_source(path, entries[pin])
            else:
                materials.wheel_tags(name, path)
                info = verify_records(path, name, verified_pin=pin, native_linux=name != original_name,
                                      hex_record=pin in args.hex_record_sha256)
            if name != original_name:
                info.update(original_filename=original_name, catalog_filename=name)
            result["verified"][pin] = info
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
        raise ValueError("Insufficient capacity to stage the selected archives")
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
            label = row.get("catalog_filename", name)
            kind = "sdist" if name.endswith(".tar.gz") else "wheel"
            expected = label if kind == "sdist" else {label}
            entry, obj = materials.stage(path, target, {(kind, pin): (expected, row["bytes"])}, info,
                                         native_linux=label != name)
            staged[pin] = target
            items[kind + ":sha256:" + pin] = entry
            objects[pin] = obj
        fetch.reviewed(manifest, parent.checksum)
        result = materials.publish_batch(parent, temp, review["source_commit"], review["roles"], items,
                                         objects, staged, set(), reserve)
    target = parent.root / "manifests" / result["batch"] / "catalog.json"
    _, current, _ = extended_catalog(manifest, parent, [(target, result["catalog_sha256"])])
    for row in additions:
        if not materials.available(current, row.get("catalog_filename", row["filename"]), row["sha256"], True, row["bytes"]):
            raise ValueError("New catalog did not retain an archive")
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
    parser.add_argument("--native-linux-sha256", action="append", default=[],
                        help="Catalog this reviewed manylinux1 wheel under its exact embedded CPython Linux tag")
    parser.add_argument("--hex-record-sha256", action="append", default=[],
                        help="Check a reviewed legacy wheel with hexadecimal SHA-256 hashes in every RECORD row")
    fetch.add_source_arguments(parser)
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
