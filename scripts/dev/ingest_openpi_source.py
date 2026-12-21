"""Check the shared LeRobot Git source offline. Append only the reviewed sparse pack on request."""

import argparse
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import zlib

from . import check_openpi_materials as openpi, ingest_image_materials as ingest, openpi_lerobot as lerobot
from . import build_capability_image as build, plan_image_updates as updates
from .check_offline_build import extended_catalog
from .image_materials import MaterialCatalog


def review(store, read, repository, repack, reserve):
    """Materialize only the four reviewed paths from the pinned commit in an ordinary local bare repo."""
    lock = json.loads(read(openpi.LOCK))
    pin = lerobot.contract(read, lock["lerobot"])
    if (lerobot.CHECKOUT, pin["revision"]) in store.packs:
        raise ValueError("LeRobot pack already indexed, run check_openpi_materials to verify it")
    if (repository != repository.resolve() or not repository.is_dir()
            or build.git(repository, "rev-parse", "--absolute-git-dir") != str(repository)
            or build.git(repository, "rev-parse", "--is-bare-repository") != "true"):
        raise ValueError("Expected an ordinary bare LeRobot repository")
    base_digest, _ = store.packs["openpi-source", lock["openpi"]]
    target = Path(store.scratch) / lerobot.CHECKOUT
    # The base Git pack needs a sealed copy and a disposable bare repo during dependency checks.
    lerobot.stage(repository, pin, target, reserve + 3 * store.blob(base_digest).stat().st_size)
    report = openpi.check(store, read=read, fork_digest=repack, staged_lerobot=target)
    return target, {
        "lerobot": report["lerobot"], "roles": report["roles"], "runtime_lock_sha256": report["lock_sha256"],
        "fork_repack_sha256": repack, "unlocked_products": report["unlocked_products"],
        "declaration_conflicts": {k: c["declaration_conflicts"] for k, c in report["candidates"].items()},
        "built": False, "installed": False, "deployed": False,
    }


def run(manifest, checksum, repository, repack, reserve, *, revision="HEAD", append_sha256=None):
    if reserve < 0 or not repack:
        raise ValueError("Require a nonnegative reserve and the verified RoboCasa repack pin")
    commit = updates.revision(build.ROOT, revision)

    @cache
    def read(path):
        return updates.git(build.ROOT, "cat-file", "blob", commit + ":" + path.relative_to(build.ROOT).as_posix())

    base = MaterialCatalog(manifest, checksum, None)
    if append_sha256 is not None and shutil.disk_usage(base.root).free < reserve:
        raise ValueError("Insufficient free space to append the Git pack")
    with tempfile.TemporaryDirectory(dir=base.root if append_sha256 is not None else None) as tmp:
        scratch = Path(tmp)
        store = MaterialCatalog(manifest, checksum, scratch)
        target, result = review(store, read, repository, repack, reserve)
        items, objects = ingest.prior_inputs(store)
        previous = manifest.read_bytes()
        if sha256(previous).hexdigest() != checksum:
            raise ValueError("Catalog changed during LeRobot review")
        parent = json.loads(previous)
        if any(ingest.encode(parent[key]) != ingest.encode(value)
               for key, value in (("items", items), ("objects", objects))):
            raise ValueError("Cannot drop or rewrite earlier materials")
        staged = {}
        source = result["lerobot"]
        ingest.register_source_pack(target, lerobot.CHECKOUT, source["revision"], items, objects, staged)
        digest, = staged
        if digest in parent["objects"]:
            raise ValueError("Conflicting existing LeRobot pack identity")
        result.update(source_commit=commit, catalog_sha256=checksum, pack_sha256=digest,
                      pack_bytes=objects[digest]["bytes"], extension=None)
        if append_sha256 is None:
            return result
        if append_sha256 != digest:
            raise ValueError("LeRobot pack differs from the reviewed SHA-256")
        receipt = ingest.publish_batch(store, scratch, commit, result["roles"], items, objects, staged, set(), reserve)
        child = store.root / "manifests" / receipt["batch"] / "catalog.json"
        extended_catalog(manifest, store, [(child, receipt["catalog_sha256"])])
        new = MaterialCatalog(child, receipt["catalog_sha256"], scratch)
        verified = openpi.check(new, read=read, fork_digest=repack)["lerobot"]
        if verified != dict(source, pack_present=True, pack_sha256=digest):
            raise ValueError("LeRobot source readback differs from the inspected checkout")
        result.update(lerobot=verified, extension=receipt)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--repository", required=True, type=Path, help="Local bare Git repository, no network access")
    parser.add_argument("--fork-repack-sha256", required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--append-sha256", help="Append only the sparse Git pack with this exact reviewed SHA-256")
    args = parser.parse_args(argv)
    try:
        result = run(args.material_catalog.absolute(), args.catalog_sha256, args.repository.absolute(),
                     args.fork_repack_sha256, args.min_free_bytes, revision=args.commit, append_sha256=args.append_sha256)
    except (KeyError, ValueError, TypeError, AttributeError, OSError, EOFError,
            tarfile.TarError, zlib.error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
