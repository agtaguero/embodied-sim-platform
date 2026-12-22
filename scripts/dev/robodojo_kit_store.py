"""Archive or read back pinned RoboDojo Kit extensions or camera materials outside the images."""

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

from local_platform.robodojo import camera_materials as camera
from local_platform.robodojo.contracts import ROOT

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


def _camera_catalog():
    lock, digest = camera.load(ROOT)
    rows, objects = {}, {}
    for name, pin in lock["files"].items():
        key = pin["sha256"]
        rows[name] = dict(kind="runtime-input", state="cached", filename=Path(name).name, url=camera.BASE + name,
                          bytes=pin["bytes"], blob_sha256=key)
        objects[key] = dict(bytes=pin["bytes"], path=f"blobs/sha256/{key[:2]}/{key}")
    return dict(schema="sim-local.materials-catalog.v1", batch="robodojo-camera-" + digest,
                purpose="runtime-inputs", lock_sha256=digest, items=rows, objects=objects)


def _prepare(folder, catalog, *, output=None, verify=None):
    if not catalog["batch"].startswith("robodojo-camera-"):
        return kit.prepare(folder, output=output, verify=verify)
    lock, digest = camera.load(ROOT)
    if digest != catalog["lock_sha256"] or (output is not None and verify is not None):
        raise ValueError("Unexpected RoboDojo camera material lock or operation")
    camera.check_tree(folder, lock["files"], readonly=False)
    if verify is not None:
        camera.check_tree(kit.ordinary_path(verify, strict=True), lock["files"], readonly=False)
    if output is not None:
        # The input here is a fresh private copy from the library on the same filesystem.
        kit.publish_new(folder, kit.ordinary_path(output))
    return dict(schema="sim-platform-robodojo-camera-review.v1", lock_sha256=digest, files=len(lock["files"]),
                output_created=output is not None, directory_checked=output is not None or verify is not None,
                simulator_started=False, release_eligible=False)


def _stage(folder, catalog, source):
    """Neither symlinks nor extra source files enter the private view used by the package verifier."""
    for name, row in catalog["items"].items():
        digest = row["blob_sha256"]
        data = kit._read(kit.ordinary_path(source(name, digest), strict=True), row["bytes"])
        if sha256(data).hexdigest() != digest:
            raise ValueError("Kit input differs from its pin: " + name)
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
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
        report = _prepare(work, catalog)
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


def review(store, *, inputs=None, reserve=None, output=None, verify=None, camera_materials=False):
    root = kit.ordinary_path(store, strict=True)
    for directory in (root / "blobs/sha256", root / "manifests"):
        if not kit.ordinary_path(directory, strict=True).is_dir():
            raise ValueError("Expected an existing material library")
    catalog = _camera_catalog() if camera_materials else _catalog()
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
        parent = kit.ordinary_path(output).parent if camera_materials and output is not None else None
        with tempfile.TemporaryDirectory(prefix="sim-kit-", dir=parent) as tmp:
            folder = Path(tmp) / "inputs"
            _stage(folder, catalog, lambda _, digest: library.blob(digest))
            report = _prepare(folder, catalog, output=output, verify=verify)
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
    parser.add_argument("--camera-materials", action="store_true", help="Select the nine camera files instead of extensions")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inputs", type=Path, help="Import locked files at their original relative paths")
    mode.add_argument("--verify", type=Path, help="Check an existing directory against the stored originals")
    mode.add_argument("--output", type=Path, help="Only with reproduction rights, create a new external input tree")
    try:
        result = review(**vars(parser.parse_args(argv)))
    except (OSError, BadZipFile, EOFError, KeyError, TypeError, ValueError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
