"""Select committed build inputs. Copy to a new offline store only after the selection has been pinned."""

import argparse
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import catalog_chain, check_offline_build as offline
else:
    import catalog_chain
    import check_offline_build as offline


def _regression(root, commit, inputs, store, include, tools, services, panda_from_catalog):
    """Select the same test files as offline_regression without invoking Docker or extracting any payload."""
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts.dev import regression_fixtures as fixtures, regression_materials as kit
    from scripts.dev import regression_service_inputs as service, regression_tools

    def read(name):
        return offline.updates.git(root, "cat-file", "blob", commit + ":" + name)

    def archive(digest, size):
        if not re.fullmatch("[a-f0-9]{64}", digest) or type(size) is not int or size < 1:
            raise ValueError("Invalid regression archive pin")
        path = store.root / "blobs/sha256" / digest[:2] / digest
        if path.stat().st_size != size:
            raise ValueError("Invalid regression archive size: " + digest)
        include(path, digest)

    recipe = json.loads(read(kit.DESCRIPTOR))
    bases = {"PYTHON_IMAGE": offline.build.pinned(recipe["base_image"])}
    objects = {line.rsplit(":", 1)[1] for line in kit.requirements(read, store)}
    for package in kit.system_lock(read, recipe)["packages"]:
        digest = package["sha256"]
        if digest not in store.debs or store.blob(digest).stat().st_size != package["size"]:
            raise ValueError("Missing or invalid regression Debian package: " + digest)
        objects.add(digest)

    _, allowed, names = next(offline.build.wheel_matches([fixtures.maniskill_requirement(read)], store.wheels, "3.12"))
    wheels = {store.wheels[name] for name in names if store.wheels[name] in allowed}
    if len(wheels) != 1:
        raise ValueError("Expected one locked ManiSkill fixture wheel")
    wheel, = wheels
    fork, twin, _, _ = fixtures.evaluator_inputs(read, store)
    objects.update((wheel, fork["receipt_sha256"], fork["repack_sha256"], store.packs[twin][0]))
    git = dict(source_commit=commit)
    result = dict(base_images=bases, required_git=git, maniskill_wheel=store.blob(wheel).relative_to(store.root).as_posix())
    if panda_from_catalog:
        result["panda_materials"] = fixtures.panda_materials(root, commit, store)
        objects.add(result["panda_materials"]["sha256"])
    else:
        git.update(panda_revision=fixtures.PANDA_REVISION, panda_subtree=fixtures.PANDA)
    result["material_objects"] = len(objects)
    for digest in sorted(objects):
        include(store.blob(digest), digest)
    if tools:
        lock, identity = regression_tools._lock(root, commit)
        result["tools_lock_sha256"] = identity["lock_sha256"]
        if lock["helm"]["size"] > 64 * 2**20:
            raise ValueError("Helm archive exceeds the regression size limit")
        archive(lock["helm"]["archive"], lock["helm"]["size"])
        for key, name in (("NODE_IMAGE", "node"), ("WEB_IMAGE", "nginx")):
            ref = bases[key] = offline.build.pinned(lock[name]["source"])
            if inputs["known_bases"][ref]["manifest"] != lock[name]["manifest"]:
                raise ValueError("Regression tool image differs from its lock: " + name)
    if services:
        raw = read(service.LOCK)
        lock = json.loads(raw)
        if lock["schema"] != "sim-platform-regression-services.v1" or lock["platform"] != "linux/amd64":
            raise ValueError("Expected the pinned amd64 service test kit")
        result.update(services=services, services_lock_sha256=sha256(raw).hexdigest())
        for role in service.MODES[services]:
            item = lock["services"][role]
            archive(item["archive_sha256"], item["archive_bytes"])
            if role != "distribution":
                archive(item["index_sha256"], item["index_bytes"])
            else:
                recipe = json.loads(read(offline.updates.CATALOG))["oidc-recovery"]
                entry, data = service.archived_recipe(root, store.root, recipe)
                include(store.root / entry["file"], entry["sha256"], data)
                result["archive_recipe"] = entry
    return result


def select(root, commit, roles, path, checksum, extensions, defaults, *, test_extensions=None, tools=False,
           services=None, panda_from_catalog=False):
    """Share the staging rules, but never open package payloads or compressed layers here."""
    path = path.absolute()
    inputs, base_store = offline.open_inputs(path, checksum)
    initial = base_store.root / inputs["material_catalog"]
    _, store, chain = offline.extended_catalog(initial, base_store, extensions)
    plan = offline.updates.automatic_plan(root, commit, roles=roles)
    if not plan["roles"] or any(row["action"] != "build" for row in plan["roles"].values()):
        raise ValueError("Select only roles with independent build recipes")
    review = offline.updates.material_review(root, plan, store)
    if review["not_indexed"]:
        raise ValueError("Missing locked inputs in the selected catalog")
    locks = offline.offline_staging.expected_materials(store, review["requirements"])
    files = {}
    sizes = {}
    generated = {}

    def include(source, digest, data=None):
        name = source.relative_to(store.root).as_posix()
        if data is None:
            if source != source.resolve() or not source.is_file():
                raise ValueError("Invalid input: " + name)
            size = source.stat().st_size
        else:
            generated[name] = data
            size = len(data)
        if size <= 0 or sizes.setdefault(digest, size) != size or files.setdefault(name, digest) != digest:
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
    chain_bytes = catalog_chain.encode(checksum, extensions) if extensions else None
    references = {ref for row in selected.values() for ref in row.values()}
    regression = None
    if test_extensions is not None:
        # Both chains start at the same original inputs. Test-only additions
        # must never extend or replace the business recipe selection.
        tests, test_chain, test_bytes = store, chain, chain_bytes
        if test_extensions != extensions:
            _, tests, test_chain = offline.extended_catalog(initial, base_store, test_extensions)
            for catalog, pin in test_extensions:
                include(Path(catalog).absolute(), pin)
            test_bytes = catalog_chain.encode(checksum, test_extensions) if test_extensions else None
        regression = _regression(root, plan["source_commit"], inputs, tests, include, tools, services, panda_from_catalog)
        references.update(regression["base_images"].values())
        regression.update(catalog_chain=test_chain, chain_file_sha256=sha256(test_bytes).hexdigest() if test_bytes else None)
    for reference in sorted(references):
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

    document = {
        "schema": "sim-platform-build-transfer.v1", "source_commit": plan["source_commit"],
        "platform": inputs["platform"], "inputs": path.relative_to(store.root).as_posix(), "inputs_sha256": checksum,
        "catalog_chain": chain, "chain_file_sha256": sha256(chain_bytes).hexdigest() if chain_bytes else None,
        "base_images": selected, "base_count": len(references), "material_objects": len(locks["objects"]),
        "files": files, "object_bytes": sizes, "unique_bytes": sum(sizes.values()),
        "logical_bytes": sum(sizes[key] for key in files.values()),
    }
    if regression is not None:
        document["regression"] = regression
    return store.root, document, chain_bytes, generated


def _checked_copy(source, target, digest, size, existing):
    if not isinstance(source, bytes) and (
            source != source.resolve() or not source.is_file() or source.stat().st_size != size):
        raise ValueError("Input changed before copy: " + digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    actual = sha256()
    with (BytesIO(source) if isinstance(source, bytes) else source.open("rb")) as stream:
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


def _transfer(root, source, selection, chain, raw, destination, reserve, *, generated, test_chain=None):
    if (not destination.is_absolute() or destination != destination.resolve() or not destination.parent.is_dir()
            or destination.exists() or destination.is_symlink() or destination.is_relative_to(source)
            or destination.is_relative_to(root) or reserve < 0):
        raise ValueError("Choose a new absolute destination outside the repository and store and a nonnegative reserve")
    remaining = selection["unique_bytes"] + len(raw) + len(chain or b"") + len(test_chain or b"")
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
            _checked_copy(generated.get(name, source / name), target, digest, size, saved.get(digest))
            if digest not in saved:
                saved[digest] = target
                remaining -= size
        if chain:
            (folder / "catalog-chain.json").write_bytes(chain)
        if test_chain:
            (folder / "test-catalog-chain.json").write_bytes(test_chain)
        (folder / "transfer.json").write_bytes(raw)
        if shutil.disk_usage(folder).free < reserve:
            raise ValueError("Free space below reserve after transfer")
        folder.rename(destination / "materials")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    offline.catalog_arguments(parser)
    parser.add_argument("--include-regression", action="store_true",
                        help="Add locked test inputs. Platform Git and, by default, Panda Git are separate")
    parser.add_argument("--panda-from-catalog", action="store_true",
                        help="Include the pinned Panda Git pack from the regression catalog")
    parser.add_argument("--test-catalog-chain", action="append", nargs=2, metavar=("FILE", "SHA256"),
                        help="Independent test chain bound to --inputs. Defaults to the build chain")
    parser.add_argument("--include-tools", action="store_true", help="Include Helm and the locked Node and Nginx images")
    parser.add_argument("--include-services", choices=("persistence", "registry", "all"),
                        help="Include service archives and the pinned historical Dockerfile for registry tests")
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
    if not args.include_regression and (
            args.test_catalog_chain or args.include_tools or args.include_services or args.panda_from_catalog):
        parser.error("Test options require --include-regression")
    try:
        path, checksum = args.inputs
        extensions = offline.catalog_extensions(args, path, checksum)
        tests = extensions if args.include_regression else None
        if args.test_catalog_chain:
            tests = offline.catalog_extensions(argparse.Namespace(catalog_chain=args.test_catalog_chain), path, checksum)
        source, selection, chain, generated = select(
            offline.build.ROOT, args.commit, args.role, Path(path), checksum, extensions,
            {key: getattr(args, key.lower()) for key in offline.DEFAULTS},
            test_extensions=tests, tools=args.include_tools, services=args.include_services,
            panda_from_catalog=args.panda_from_catalog,
        )
        raw = (json.dumps(selection, sort_keys=True, indent=2) + "\n").encode()
        pin = sha256(raw).hexdigest()
        if args.destination:
            if args.selection_sha256 != pin:
                raise ValueError("Selection changed since preview")
            test_chain = catalog_chain.encode(checksum, tests) if tests else None
            _transfer(offline.build.ROOT, source, selection, chain, raw, args.destination, args.min_free_bytes,
                      generated=generated, test_chain=test_chain)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(selection=selection, selection_sha256=pin, copied=args.destination is not None), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
