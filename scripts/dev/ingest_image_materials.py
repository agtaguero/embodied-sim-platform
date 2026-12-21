"""Append locked release files or local Git sources to the offline catalog. No downloads."""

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
import sys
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
    if set(roles) == {"software-regression"}:
        if __package__:
            from . import regression_materials as kit
        else:
            import regression_materials as kit
        revision = updates.revision(root, commit)

        def read(path):
            return updates.git(root, "cat-file", "blob", revision + ":" + path)

        pins = {}
        for package in kit.system_lock(read, json.loads(read(kit.DESCRIPTOR)))["packages"]:
            pins["deb", package["sha256"]] = (None, package["size"])
        for _, hashes, names in kit.wheel_constraints(read, filenames):
            for digest in hashes:
                pins.setdefault(("wheel", digest), (set(), None))[0].update(names)
        return revision, pins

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
        elif row["kind"] == "build-input":
            allow("build-input", row["sha256"], row["name"], row["bytes"])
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


def prior_inputs(catalog, *, test_manifest=None):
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
    for digest, name in catalog.build_inputs.items():
        add("build-input", digest, filename=name, expected_sha256=digest)
    for digest in catalog.debs:
        add("deb", digest, expected_sha256=digest)
    for checksum, digest in catalog.npm.items():
        add("npm", digest, expected_sha512=checksum)
    for (name, commit), (digest, tree) in catalog.packs.items():
        add("git-pack", digest, name=name, version=commit, format="git-pack-v2-sparse", root_tree=tree)
    if test_manifest is not None:
        raw = Path(test_manifest).read_bytes()
        if sha256(raw).hexdigest() != catalog.checksum:
            raise ValueError("Test material parent changed during intake")
        parent = json.loads(raw)
        if encode(items) != encode(parent["items"]) or encode(objects) != encode(parent["objects"]):
            raise ValueError("Start test tool intake from an additive build catalog")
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
    tags = metadata.get_all("Tag", [])
    # Older scikit-build emitted a blank separator immediately before the Tag lines.
    # Only accept the exact all-Tag trailer. Do not infer tags from prose or merge two sources.
    if not tags and metadata.get_all("Generator") == ["skbuild 0.17.6"]:
        trailer = metadata.get_payload()
        if isinstance(trailer, str) and re.fullmatch(r"(?:Tag: [a-zA-Z0-9._-]+\r?\n)+", trailer):
            tags = [line.removeprefix("Tag: ") for line in trailer.splitlines()]
    for tag in tags:
        expected.difference_update(expand(tag))
    if expected:
        raise ValueError("Wheel tags disagree with the filename: " + filename)


def available(store, filename, digest, verify, size=None):
    wheel = filename.endswith(".whl")
    current = (store.wheels if wheel else store.sdists).get(filename)
    if current is None:
        return False
    if current != digest:
        raise ValueError("Catalog digest differs for " + filename)
    if verify:
        path = store.blob(digest)
        if size is not None and path.stat().st_size != size:
            raise ValueError("Distribution size differs for " + filename)
        with path.open("rb") as stream:
            if build.copy_digest(stream) != digest:
                raise ValueError("Object digest differs for " + filename)
        if wheel:
            wheel_tags(filename, path)
    return True


def native_linux_name(filename):
    """Narrow a reviewed manylinux1 label to the embedded CPython Linux ABI without repacking."""
    pattern = r"[a-zA-Z0-9_.+]+-[a-zA-Z0-9_.+]+-(cp3(?:10|11))-\1-manylinux1_x86_64\.whl"
    if not re.fullmatch(pattern, filename):
        raise ValueError("Expected a single CPython manylinux1 x86_64 wheel")
    return filename.removesuffix("manylinux1_x86_64.whl") + "linux_x86_64.whl"


def stage(path, temp, pins, planned, *, native_linux=False):
    name = native_linux_name(path.name) if native_linux else path.name
    kind = next((kind for suffix, kind in ((".whl", "wheel"), (".deb", "deb"), (".tgz", "npm"), (".tar.gz", "sdist"))
                 if name.endswith(suffix)), None)
    # A locked source repack can end in .tar.gz just like a Python source release.
    if any(key[0] == "build-input" and value[0] == name for key, value in pins.items()):
        kind = "build-input"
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
            or (kind == "wheel" and name not in expected) or (kind in {"sdist", "build-input"} and name != expected)):
        raise ValueError("Archive does not match the selected roles and commit: " + name)
    if kind == "wheel":
        wheel_tags(name, temp)
    row = {"state": "cached", "kind": kind, "blob_sha256": digest}
    if kind in {"wheel", "sdist", "build-input"}:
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
    if "software-regression" in roles and (supersede or len(roles) != 1):
        raise ValueError("Test tools require their own additive catalog batch")
    revision, pins = locked_inputs(root, commit, roles, catalog, {f.name for f in files if f.suffix == ".whl"})
    items, objects = prior_inputs(catalog, test_manifest=manifest if "software-regression" in roles else None)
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
        return publish_batch(catalog, temp, revision, roles, items, objects, staged, replaced, min_free_bytes)


def _stage_sources(read, descriptor, directory, work, catalog, reserve):
    spec = json.loads(read(descriptor))
    compat = [runtime for runtime in spec["runtimes"] if "compatibility" in runtime]
    if compat:
        if len(spec["runtimes"]) != 1 or spec["sources"]:
            raise ValueError("MimicGen requires its isolated four-source recipe")
        runtime, = compat
        lines = build.locked_wheel_requirements(read(updates.native_lock_path(descriptor, runtime)))
        contract = build.mimicgen_inputs(read, runtime, lines)
        records = build.stage_mimicgen_sources(contract, directory, work, store=catalog, min_free_bytes=reserve)
        return [(item["name"], item) for item in records]
    records = build.stage_registered_sources(
        spec["sources"], read, directory, work, store=catalog, min_free_bytes=reserve
    )
    return [(source["checkout"], item) for source, item in zip(spec["sources"], records, strict=True)]


def register_source_pack(repo, name, commit, items, objects, staged):
    """Record a verified sparse checkout, leaving all existing identities intact."""
    tree = build.git(repo, "rev-parse", "HEAD^{tree}")
    pack, = (repo / ".git/objects/pack").glob("*.pack")
    with pack.open("rb") as stream:
        digest = build.copy_digest(stream)
        os.fchmod(stream.fileno(), 0o400)
        os.fsync(stream.fileno())
    row = {"kind": "git-pack", "state": "cached", "blob_sha256": digest, "name": name,
           "version": commit, "format": "git-pack-v2-sparse", "root_tree": tree}
    if items.setdefault("git-pack:sha256:" + digest, row) != row:
        raise ValueError("A Git pack has conflicting checkout names")
    obj = {"bytes": pack.stat().st_size, "path": f"blobs/sha256/{digest[:2]}/{digest}"}
    if objects.setdefault(digest, obj) != obj:
        raise ValueError("Existing Git pack has a different object identity")
    staged[digest] = pack


def ingest_panda(root, commit, roles, manifest, checksum, directory, min_free_bytes):
    """Keep only the committed Panda subtree and sparse Git identity for software tests."""
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts.dev import regression_fixtures as fixtures

    directory = Path(directory).absolute()
    if (roles != ["software-regression"] or directory != directory.resolve()
            or not directory.is_dir() or min_free_bytes < 0):
        raise ValueError("Select software-regression, an ordinary Panda checkout and a nonnegative reserve")
    revision = updates.revision(root, commit)
    fixtures.check_panda_revision(root, revision)
    catalog = MaterialCatalog(manifest, checksum, None)
    items, objects = prior_inputs(catalog, test_manifest=manifest)
    if (fixtures.PANDA_PACK, fixtures.PANDA_REVISION) in catalog.packs:
        raise ValueError("Panda pack already registered in this test catalog")
    with tempfile.TemporaryDirectory(dir=catalog.root, prefix=".incoming-") as scratch:
        temp = Path(scratch)
        repo = temp / "panda"
        build.sparse_source(directory, fixtures.PANDA_REVISION, [fixtures.PANDA], repo, min_free_bytes=min_free_bytes)
        if not (repo / fixtures.PANDA / "panda.xml").is_file():
            raise ValueError("Panda XML missing from its pinned Git tree")
        staged = {}
        register_source_pack(repo, fixtures.PANDA_PACK, fixtures.PANDA_REVISION, items, objects, staged)
        return publish_batch(catalog, temp, revision, roles, items, objects, staged, set(), min_free_bytes)


def ingest_sources(root, commit, roles, manifest, checksum, directory, min_free_bytes):
    """Exercise the builder's source checks, retaining only missing sparse Git packs."""
    directory = Path(directory).absolute()
    if not roles or directory != directory.resolve() or not directory.is_dir() or min_free_bytes < 0:
        raise ValueError("Select roles, an ordinary checkout directory and a nonnegative free space reserve")
    result = updates.plan(root, commit, initial=True, roles=roles)
    if any(row["action"] != "build" or row["capability"] != "native" for row in result["roles"].values()):
        raise ValueError("Only independent native image recipes can import Git sources")
    revision = result["source_commit"]

    def read(path):
        return updates.git(root, "cat-file", "blob", revision + ":" + path)

    base = MaterialCatalog(manifest, checksum, None)
    requirements = updates.material_review(root, result, base)["requirements"]
    expected = {(r["name"], r["revision"]) for r in requirements if r["kind"] == "git-pack"}
    if {role for r in requirements if r["kind"] == "git-pack" for role in r["roles"]} != set(roles):
        raise ValueError("Every selected role must have registered Git inputs")
    descriptors = sorted({row["recipe"]["materials"] for row in result["roles"].values()})
    items, objects = prior_inputs(base)
    # Each already indexed pack may need a sealed copy and a temporary bare repository.
    cached = sum(objects[base.packs[key][0]]["bytes"] for key in expected if key in base.packs)
    if shutil.disk_usage(base.root).free < min_free_bytes + 3 * cached:
        raise ValueError("Insufficient capacity to open the source catalogs")
    with tempfile.TemporaryDirectory(dir=base.root, prefix=".incoming-") as scratch:
        temp = Path(scratch)
        catalog = MaterialCatalog(manifest, checksum, temp)
        staged, seen = {}, set()
        for i, descriptor in enumerate(descriptors):
            work = temp / str(i)
            records = _stage_sources(read, descriptor, directory, work, catalog, min_free_bytes)
            for name, record in records:
                key = name, record["commit"]
                if key not in expected:
                    raise ValueError("Source checkout differs from the reviewed plan")
                seen.add(key)
                if key in catalog.packs:
                    continue
                repo = work / "sources" / record["destination"]
                register_source_pack(repo, name, key[1], items, objects, staged)
        if seen != expected or catalog.external != expected - catalog.packs.keys():
            raise ValueError("Incomplete native source inventory")
        return publish_batch(catalog, temp, revision, roles, items, objects, staged, set(), min_free_bytes)


def publish_batch(catalog, temp, revision, roles, items, objects, staged, replaced, min_free_bytes):
    checksum = catalog.checksum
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--role", action="append", required=True)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--incoming", type=Path)
    mode.add_argument("--source-directory", type=Path, help="Parent of registered local Git checkouts")
    mode.add_argument("--panda-repository", type=Path, help="Local MuJoCo Menagerie Git repository for software-regression")
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--supersede-sha256", action="append", default=[],
                        help="Prior digest to replace in this new view for a changed, same-name wheel or sdist")
    args = parser.parse_args(argv)
    try:
        selected = build.ROOT, args.commit, args.role, args.material_catalog, args.catalog_sha256
        if args.incoming is None and args.supersede_sha256:
            raise ValueError("Git intake cannot supersede release files")
        if args.panda_repository is not None:
            receipt = ingest_panda(*selected, args.panda_repository, args.min_free_bytes)
        elif args.source_directory is not None:
            receipt = ingest_sources(*selected, args.source_directory, args.min_free_bytes)
        else:
            receipt = ingest(*selected, args.incoming, args.min_free_bytes, supersede=args.supersede_sha256)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(receipt, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
