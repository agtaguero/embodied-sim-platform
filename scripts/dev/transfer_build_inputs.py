"""Select committed build inputs. Copy to a new offline store only after the selection has been pinned."""

import argparse
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

if __package__:
    from . import catalog_chain, check_offline_build as offline
else:
    import catalog_chain
    import check_offline_build as offline


def select(root, commit, roles, path, checksum, extensions, defaults):
    """Share the staging rules, but never open package payloads or compressed layers here."""
    path = path.absolute()
    inputs, store = offline.open_inputs(path, checksum)
    initial = store.root / inputs["material_catalog"]
    _, store, chain = offline.extended_catalog(initial, store, extensions)
    plan = offline.updates.automatic_plan(root, commit, roles=roles)
    if not plan["roles"] or any(row["action"] != "build" for row in plan["roles"].values()):
        raise ValueError("Select only roles with independent build recipes")
    review = offline.updates.material_review(root, plan, store)
    if review["not_indexed"]:
        raise ValueError("Missing locked inputs in the selected catalog")
    locks = offline.offline_staging.expected_materials(store, review["requirements"])
    files = {}
    sizes = {}

    def include(source, digest):
        name = source.relative_to(store.root).as_posix()
        size = source.stat().st_size
        if (source != source.resolve() or not source.is_file() or size <= 0
                or sizes.setdefault(digest, size) != size or files.setdefault(name, digest) != digest):
            raise ValueError("Invalid or conflicting input: " + name)

    include(path, checksum)
    include(initial, chain[0])
    for catalog, pin in extensions:
        include(Path(catalog).absolute(), pin)
    for digest in locks["objects"]:
        include(store.blob(digest), digest)

    selected = {}
    for role, arguments in review["base_inputs"].items():
        selected[role] = {
            name: offline.build.pinned(ref if ref is not None else defaults.get(name)) for name, ref in arguments.items()
        }
    references = sorted({ref for row in selected.values() for ref in row.values()})
    for reference in references:
        record = inputs["known_bases"][reference]
        base = offline.resolve_base(store.root, reference, record)
        digest = reference.partition("@sha256:")[2]
        include(store.root / "blobs/sha256" / digest[:2] / digest, digest)
        folder = store.root / "manifests" / record["batch"] / record["location"]
        for name in ("oci-layout", "index.json"):
            include(folder / name, sha256((folder / name).read_bytes()).hexdigest())
        for pin in (base.manifest, base.config):
            include(folder / "blobs/sha256" / pin[7:], pin[7:])
        for layer, pin in base.layers:
            include(layer, pin)

    chain_bytes = catalog_chain.encode(checksum, extensions) if extensions else None
    document = {
        "schema": "sim-platform-build-transfer.v1", "source_commit": plan["source_commit"],
        "platform": inputs["platform"], "inputs": path.relative_to(store.root).as_posix(), "inputs_sha256": checksum,
        "catalog_chain": chain, "chain_file_sha256": sha256(chain_bytes).hexdigest() if chain_bytes else None,
        "base_images": selected, "base_count": len(references), "material_objects": len(locks["objects"]),
        "files": files, "object_bytes": sizes, "unique_bytes": sum(sizes.values()),
        "logical_bytes": sum(sizes[key] for key in files.values()),
    }
    return store.root, document, chain_bytes


def _checked_copy(source, target, digest, size, existing):
    if source != source.resolve() or not source.is_file() or source.stat().st_size != size:
        raise ValueError("Input changed before copy: " + digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    actual = sha256()
    with source.open("rb") as stream:
        # Verify even distinct source files sharing a digest. Link only inside the new destination.
        with (target.open("xb") if existing is None else nullcontext()) as out:
            remaining = size
            while remaining:
                block = stream.read(min(2**20, remaining))
                if not block:
                    raise ValueError("Truncated input: " + digest)
                actual.update(block)
                if out is not None:
                    out.write(block)
                remaining -= len(block)
            if stream.read(1) or actual.hexdigest() != digest:
                raise ValueError("Input digest mismatch: " + digest)
    if existing is not None:
        os.link(existing, target)


def _transfer(root, source, selection, chain, raw, destination, reserve):
    if (not destination.is_absolute() or destination != destination.resolve() or not destination.parent.is_dir()
            or destination.exists() or destination.is_symlink() or destination.is_relative_to(source)
            or destination.is_relative_to(root) or reserve < 0):
        raise ValueError("Choose a new absolute destination outside the repository and store and a nonnegative reserve")
    remaining = selection["unique_bytes"] + len(raw) + len(chain or b"")
    if shutil.disk_usage(destination.parent).free < reserve + remaining:
        raise ValueError("Insufficient space for the selection and reserve")
    destination.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        folder = Path(temporary)
        saved = {}
        for name, digest in sorted(selection["files"].items()):
            if shutil.disk_usage(folder).free < reserve + remaining:
                raise ValueError("Insufficient space during transfer")
            target = folder / name
            size = selection["object_bytes"][digest]
            _checked_copy(source / name, target, digest, size, saved.get(digest))
            if digest not in saved:
                saved[digest] = target
                remaining -= size
        if chain:
            (folder / "catalog-chain.json").write_bytes(chain)
        (folder / "transfer.json").write_bytes(raw)
        if shutil.disk_usage(folder).free < reserve:
            raise ValueError("Free space below reserve after transfer")
        folder.rename(destination / "materials")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    offline.catalog_arguments(parser)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--role", action="append", default=[])
    for key in offline.DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"))
    parser.add_argument("--destination", type=Path, help="New private folder for a materials/ subtree")
    parser.add_argument("--min-free-bytes", type=int)
    parser.add_argument("--selection-sha256", help="Digest from the preview with the same commit, roles and pins")
    args = parser.parse_args(argv)
    options = (args.destination, args.min_free_bytes, args.selection_sha256)
    if any(x is None for x in options) and not all(x is None for x in options):
        parser.error("Supply destination, min-free-bytes and selection-sha256 together")
    try:
        path, checksum = args.inputs
        source, selection, chain = select(
            offline.build.ROOT, args.commit, args.role, Path(path), checksum,
            offline.catalog_extensions(args, path, checksum), {key: getattr(args, key.lower()) for key in offline.DEFAULTS},
        )
        raw = (json.dumps(selection, sort_keys=True, indent=2) + "\n").encode()
        pin = sha256(raw).hexdigest()
        if args.destination:
            if args.selection_sha256 != pin:
                raise ValueError("Selection changed since preview")
            _transfer(offline.build.ROOT, source, selection, chain, raw, args.destination, args.min_free_bytes)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(selection=selection, selection_sha256=pin, copied=args.destination is not None), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
