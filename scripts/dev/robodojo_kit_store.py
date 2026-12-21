"""Archive or read back the six external RoboDojo Kit inputs, separately from build materials."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from zipfile import BadZipFile
import zlib

from . import ingest_image_materials as ingest, prepare_robodojo_kit as kit
from .image_materials import MaterialCatalog


def _catalog():
    lock = kit.ordinary_path(kit.LOCK, strict=True)
    if lock.stat().st_size > kit.INDEX_LIMIT:
        raise ValueError("Oversized Kit input lock")
    raw = kit._read(lock, lock.stat().st_size)
    digest = sha256(raw).hexdigest()
    extensions = json.loads(raw, object_pairs_hook=kit._unique)["extensions"]
    rows, objects = {}, {}
    for product in extensions.values():
        for field in ("registry", "index", "archive"):
            entry = product[field]
            name, key, size = (entry[k] for k in ("filename", "sha256", "bytes"))
            limit = kit.ARCHIVE_LIMIT if field == "archive" else kit.INDEX_LIMIT
            if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\.(gz|zip)", name)
                    or not re.fullmatch("[a-f0-9]{64}", key) or type(size) is not int or not 0 < size <= limit):
                raise ValueError("Invalid Kit input pin")
            rows[name] = dict(kind="runtime-input", state="cached", filename=name, url=entry["url"], bytes=size,
                              blob_sha256=key)
            objects[key] = dict(bytes=size, path=f"blobs/sha256/{key[:2]}/{key}")
    if set(extensions) != {kit.URDF, kit.PIP} or len(rows) != 6 or len(objects) != 6:
        raise ValueError("Expected six distinct Kit releases")
    return dict(schema="sim-local.materials-catalog.v1", batch="robodojo-kit-" + digest,
                purpose="runtime-inputs", lock_sha256=digest, items=rows, objects=objects)


def _stage(folder, catalog, source):
    """Neither symlinks nor extra source files enter the private view used by the package verifier."""
    for name, row in catalog["items"].items():
        digest = row["blob_sha256"]
        data = kit._read(source(name, digest), row["bytes"])
        if sha256(data).hexdigest() != digest:
            raise ValueError("Kit input differs from its pin: " + name)
        with (folder / name).open("xb") as dst:
            dst.write(data)
            dst.flush()
            os.fsync(dst.fileno())


def _publish(root, incoming, catalog, raw, manifest, checksum, reserve):
    if type(reserve) is not int or reserve < 0:
        raise ValueError("Provide a nonnegative free space reserve for intake")
    incoming = kit.ordinary_path(incoming, strict=True)
    required = sum(row["bytes"] for row in catalog["objects"].values())
    if shutil.disk_usage(root).free < reserve + required + len(raw):
        raise ValueError("Insufficient space to verify the Kit inputs")
    with tempfile.TemporaryDirectory(dir=root, prefix=".kit-") as tmp:
        work = Path(tmp)
        _stage(work, catalog, lambda name, _: incoming / name)
        report = kit.prepare(work)
        if report["lock_sha256"] != catalog["lock_sha256"]:
            raise ValueError("Kit lock changed during intake")
        pending = work / "catalog.json"
        with pending.open("xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if shutil.disk_usage(root).free < reserve:
            raise ValueError("Insufficient Kit store reserve")
        added = 0
        for name, entry in catalog["items"].items():
            digest = entry["blob_sha256"]
            if ingest.publish(work / name, root / catalog["objects"][digest]["path"], digest):
                added += entry["bytes"]
        # This is the only discoverable receipt. A retry reuses complete objects left before this step.
        created = ingest.publish(pending, manifest, checksum)
    return report, added, created


def review(store, *, inputs=None, reserve=None, output=None, verify=None):
    root = kit.ordinary_path(store, strict=True)
    for directory in (root / "blobs/sha256", root / "manifests"):
        if not kit.ordinary_path(directory, strict=True).is_dir():
            raise ValueError("Expected an existing material library")
    catalog = _catalog()
    raw = ingest.encode(catalog)
    checksum = sha256(raw).hexdigest()
    manifest = root / "manifests" / catalog["batch"] / "catalog.json"
    if output is not None and kit.ordinary_path(output).is_relative_to(root):
        raise ValueError("Keep installed Kit files outside the material library")
    if inputs is not None:
        if output is not None or verify is not None:
            raise ValueError("Keep intake separate from materialization or installation checks")
        report, added, created = _publish(root, inputs, catalog, raw, manifest, checksum, reserve)
    else:
        if reserve is not None:
            raise ValueError("The store reserve only applies to intake")
        added, created = 0, False
    library = MaterialCatalog(manifest, checksum, None)
    if inputs is None:
        with tempfile.TemporaryDirectory(prefix="sim-kit-") as tmp:
            _stage(Path(tmp), catalog, lambda _, digest: library.blob(digest))
            report = kit.prepare(Path(tmp), output=output, verify=verify)
    else:
        for digest in catalog["objects"]:
            library.blob(digest)
    if report["lock_sha256"] != catalog["lock_sha256"]:
        raise ValueError("Kit lock changed during review")
    return dict(report, batch=catalog["batch"], catalog_sha256=checksum, catalog_created=created,
                new_blob_bytes=added, input_bytes=sum(row["bytes"] for row in catalog["objects"].values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=int, dest="reserve", help="Required for intake")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inputs", type=Path, help="Import only the six locked files from this directory")
    mode.add_argument("--verify", type=Path, help="Check an existing exts/3 against the stored originals")
    mode.add_argument("--output", type=Path, help="Only with reproduction rights, build a new external exts/3")
    try:
        result = review(**vars(parser.parse_args(argv)))
    except (OSError, BadZipFile, EOFError, KeyError, TypeError, ValueError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
