"""Append a reviewed batch of local archives to the offline build catalog. No downloads."""

from __future__ import annotations

import argparse
from email.parser import BytesParser
from hashlib import sha256, sha512
from itertools import product
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from zipfile import BadZipFile, ZipFile

if __package__:
    from . import build_capability_image as build, plan_image_updates as updates, prepare_mimicgen_sdists as sources
    from .image_materials import MaterialCatalog
else:
    import build_capability_image as build
    import plan_image_updates as updates
    import prepare_mimicgen_sdists as sources
    from image_materials import MaterialCatalog


def locked_inputs(root, commit, roles, catalog, filenames):
    """Use a single Git revision. Do not execute any code from the submitted archives or commit."""
    result = updates.plan(root, commit, initial=True, roles=roles)
    blocked = [key for key, row in result["roles"].items() if row["action"] != "build"]
    if blocked:
        raise ValueError("No independent recipe for " + ", ".join(blocked))
    revision = result["source_commit"]
    pins = {}

    def allow(kind, digest, name=None, size=None):
        key = (kind, digest)
        if kind == "wheel":
            pins.setdefault(key, (set(), None))[0].add(name)
        elif pins.setdefault(key, (name, size)) != (name, size):
            raise ValueError("Ambiguous archive for " + digest)

    for row in updates.material_review(root, result, catalog)["requirements"]:
        if row["kind"] == "npm":
            allow("npm", row["sha512"])
        elif row["kind"] == "deb":
            allow("deb", row["sha256"], size=row["bytes"])
        elif row["kind"] == "wheel":
            vendor = row["filename"]
            if vendor:
                names = [vendor] if vendor in filenames else []
            else:
                _, _, names = next(build.wheel_matches([row["name"]], filenames, row["python"]))
            for name in names:
                for digest in row["sha256"]:
                    allow("wheel", digest, name)

    def read(path):
        name = path.relative_to(build.ROOT).as_posix()
        return updates.git(root, "cat-file", "blob", revision + ":" + name)

    for recipe, (role, _) in sources.SPECS.items():
        if role not in result["roles"]:
            continue
        spec = sources.registered(recipe, read=read)
        for row in spec["sdists"]:
            allow("sdist", row["source_sha256"], row["source"], row["source_bytes"])
        for name, digest in sources.backend_pins(spec, read(sources.BACKEND_LOCK)).values():
            allow("wheel", digest, name)
    return revision, pins


def prior_inputs(catalog):
    """Copy the build reader's eligible identities, never a stale image inventory or host paths."""
    items, objects = {}, {}

    def add(kind, digest, **fields):
        path = catalog.blob(digest)
        obj = {"path": path.relative_to(catalog.root).as_posix(), "bytes": path.stat().st_size}
        row = {"kind": kind, "state": "cached", "blob_sha256": digest, **fields}
        key = kind + ":sha256:" + digest
        if items.setdefault(key, row) != row:
            raise ValueError("Ambiguous parent identity for " + digest)
        objects[digest] = obj

    for kind, entries in (("wheel", catalog.wheels), ("sdist", catalog.sdists)):
        for name, digest in entries.items():
            add(kind, digest, filename=name, expected_sha256=digest)
    for digest in catalog.debs:
        add("deb", digest, expected_sha256=digest)
    for checksum, digest in catalog.npm.items():
        add("npm", digest, expected_sha512=checksum)
    for (name, commit), (digest, tree) in catalog.packs.items():
        add("git-pack", digest, name=name, version=commit, format="git-pack-v2-sparse", root_tree=tree)
    return items, objects


def encode(doc):
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode()


def wheel_tags(filename, path):
    """A multi-platform lock can allow a different architecture's bytes under a renamed file."""
    fields = filename.removesuffix(".whl").split("-")
    if len(fields) == 6 and not re.fullmatch(r"[0-9][a-zA-Z0-9_.]*", fields[2]):
        raise ValueError("Invalid wheel build tag: " + filename)

    def expand(value):
        parts = value.split("-")
        if len(parts) != 3 or any(not part or part.count(".") > 30 for part in parts):
            raise ValueError("Invalid wheel tag")
        return product(*(field.split(".") for field in parts))

    try:
        with ZipFile(path) as archive:
            entries = [r for r in archive.infolist() if r.filename.count("/") == 1
                       and r.filename.endswith(".dist-info/WHEEL")]
            if len(entries) != 1 or entries[0].file_size > 128 * 1024:
                raise ValueError("Expected one top-level WHEEL file")
            metadata = BytesParser().parsebytes(archive.read(entries[0]), headersonly=True)
    except BadZipFile as exc:
        raise ValueError("Invalid wheel: " + filename) from exc
    expected = set(expand("-".join(fields[-3:])))
    for tag in metadata.get_all("Tag", []):
        expected.difference_update(expand(tag))
    if expected:
        raise ValueError("Wheel tags disagree with the filename: " + filename)


def stage(path, temp, pins, planned):
    name = path.name
    kind = next((kind for suffix, kind in ((".whl", "wheel"), (".deb", "deb"), (".tgz", "npm"), (".tar.gz", "sdist"))
                 if name.endswith(suffix)), None)
    if not kind:
        raise ValueError("Unsupported archive: " + name)
    sha, npm = sha256(), sha512() if kind == "npm" else None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source, temp.open("xb") as target:
        current = os.fstat(source.fileno())
        if not os.path.samestat(current, planned) or current.st_size != planned.st_size:
            raise ValueError("Input changed after capacity check: " + name)
        for block in iter(lambda: source.read(1024 * 1024), b""):
            if target.tell() + len(block) > planned.st_size:
                raise ValueError("Input grew after capacity check: " + name)
            sha.update(block)
            if npm:
                npm.update(block)
            target.write(block)
        size = target.tell()
        if size != planned.st_size:
            raise ValueError("Input truncated while reading: " + name)
        target.flush()
        os.fchmod(target.fileno(), 0o400)
        os.fsync(target.fileno())
    digest = sha.hexdigest()
    origin = npm.hexdigest() if npm else digest
    expected, length = pins.get((kind, origin), (None, None))
    if (not size or (kind, origin) not in pins or (length is not None and size != length)
            or (kind == "wheel" and name not in expected) or (kind == "sdist" and name != expected)):
        raise ValueError("Archive does not match the selected roles and commit: " + name)
    if kind == "wheel":
        wheel_tags(name, temp)
    row = {"state": "cached", "kind": kind, "blob_sha256": digest}
    if kind in {"wheel", "sdist"}:
        row["filename"] = name
    if npm:
        row["expected_sha512"] = origin
    else:
        row["expected_sha256"] = digest
    return row, {"bytes": size, "path": f"blobs/sha256/{digest[:2]}/{digest}"}


def publish(staged, target, checksum):
    """Publish only complete files. Concurrent writers may have installed the same bytes."""
    if target.resolve() != target:
        raise ValueError("Indirect catalog destination")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.link(staged, target)
    except FileExistsError:
        if target.is_symlink() or not target.is_file() or target.stat().st_size != staged.stat().st_size:
            raise ValueError("Invalid existing catalog entry")
        with target.open("rb") as stream:
            if build.copy_digest(stream) != checksum:
                raise ValueError("Existing catalog bytes differ: " + target.name)
        return False
    parent = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return True


def ingest(root, commit, roles, manifest, checksum, incoming, min_free_bytes, *, supersede=()):
    catalog = MaterialCatalog(manifest, checksum, None)
    directory = Path(incoming).absolute()
    if not roles or directory != directory.resolve() or not directory.is_dir() or min_free_bytes < 0:
        raise ValueError("Select roles, an ordinary input directory and a nonnegative free space reserve")
    files = {f: f.lstat() for f in sorted(directory.iterdir())}
    if not files or any(not stat.S_ISREG(item.st_mode) for item in files.values()):
        raise ValueError("The input batch must contain only ordinary release files")
    before = sum(info.st_size for info in files.values())
    if shutil.disk_usage(catalog.root).free < min_free_bytes + before:
        raise ValueError("Insufficient capacity to stage the whole input batch")
    revision, pins = locked_inputs(root, commit, roles, catalog, {f.name for f in files if f.suffix == ".whl"})
    items, objects = prior_inputs(catalog)
    replaced = set()
    with tempfile.TemporaryDirectory(dir=catalog.root, prefix=".incoming-") as scratch:
        temp = Path(scratch)
        staged = {}
        for i, path in enumerate(files):
            file = temp / str(i)
            row, obj = stage(path, file, pins, files[path])
            digest = row["blob_sha256"]
            if digest in staged:
                raise ValueError("Duplicate file content in batch: " + path.name)
            staged[digest] = file
            kind = row["kind"]
            if kind in {"wheel", "sdist"}:
                parent = catalog.wheels if kind == "wheel" else catalog.sdists
                old = parent.get(path.name)
                if old and old != digest:
                    if old not in supersede:
                        raise ValueError("Same filename has another digest in the parent: " + path.name)
                    del items[kind + ":sha256:" + old]
                    replaced.add(old)
            key = kind + ":sha256:" + digest
            if items.setdefault(key, row) != row or objects.setdefault(digest, obj) != obj:
                raise ValueError("Existing catalog identity differs: " + path.name)

        if replaced != set(supersede):
            raise ValueError("Superseded digest must identify a changed, same-name wheel or source archive")
        for digest in replaced - {item["blob_sha256"] for item in items.values()}:
            del objects[digest]
        doc = {"schema": "sim-local.materials-catalog.v1", "purpose": "build-inputs", "commit": revision,
               "roles": sorted(set(roles)), "parent_sha256": checksum, "items": items, "objects": objects,
               "intake": sorted(staged), "superseded": sorted(replaced)}
        batch = "build-" + sha256(encode(doc)).hexdigest()
        preview = temp / "manifests" / batch / "catalog.json"
        preview.parent.mkdir(parents=True)
        data = encode({**doc, "batch": batch})
        result = sha256(data).hexdigest()
        with preview.open("xb") as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), 0o400)
            os.fsync(file.fileno())
        # The real reader must accept this combination before any new object becomes visible.
        MaterialCatalog(preview, result, None)
        if shutil.disk_usage(catalog.root).free < min_free_bytes:
            raise ValueError("Insufficient free space to publish")
        added = 0
        for digest, source in staged.items():
            if publish(source, catalog.root / objects[digest]["path"], digest):
                added += objects[digest]["bytes"]
        target = catalog.root / preview.relative_to(temp)
        publish(preview, target, result)
    MaterialCatalog(target, result, None)
    return {"batch": batch, "catalog_sha256": result, "source_commit": revision, "inputs": len(staged),
            "new_blob_bytes": added, "parent_sha256": checksum, "superseded": sorted(replaced)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--role", action="append", required=True)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--incoming", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--supersede-sha256", action="append", default=[],
                        help="Prior digest to replace in this new view for a changed, same-name wheel or sdist")
    args = parser.parse_args()
    try:
        receipt = ingest(build.ROOT, args.commit, args.role, args.material_catalog, args.catalog_sha256,
                         args.incoming, args.min_free_bytes, supersede=args.supersede_sha256)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(receipt, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
