"""Review LIBERO source inputs or compare two offline wheel sets. Never run or register their code."""

import argparse
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from tarfile import TarError
import tempfile
from zipfile import BadZipFile

if __package__:
    from . import check_libero_materials as materials, libero_products as products, libero_recipe, libero_toolchain
else:
    import check_libero_materials as materials
    import libero_products as products
    import libero_recipe
    import libero_toolchain


def inspect(store, *, read=Path.read_bytes, verify=False):
    inputs = materials.check(store, read=read, verify=verify)
    if inputs["missing"] or inputs["unlocked_products"] != sorted(products.TAGS):
        raise ValueError("Missing LIBERO inputs or changed set of unregistered products")
    lock = json.loads(read(materials.LOCK))
    shared = materials.sources.registered("libero-replay", read=read)
    pins = materials.sources.backend_pins(shared, read(materials.sources.BACKEND_LOCK))
    cmake = lock["build_cmake"]
    pins["cmake"] = cmake["filename"], cmake["sha256"]
    if shared["python_version"] != "3.10.12" or inputs["build_inputs"] != {k: v[0] for k, v in pins.items()}:
        raise ValueError("Wrong target or build inputs")
    profiles = {}
    for row in lock["packages"]:
        if row["name"] in products.TAGS:
            archive = store.blob(row["sha256"])
            if archive.stat().st_size != row["bytes"] or row["bytes"] > products.LIMIT:
                raise ValueError("Source size differs or exceeds the review budget")
            profiles[row["name"]] = products.source_profile(row, archive.read_bytes())
    return inputs, profiles, shared, pins, {row["name"]: row["version"] for row in lock["packages"]}


def _directories(first, repeat, output, expected):
    for path in (first, repeat):
        if not path.is_absolute() or path.resolve() != path or not path.is_dir():
            raise ValueError("Use absolute ordinary product directories")
        if {entry.name for entry in path.iterdir()} != expected:
            raise ValueError("Expected exactly the three wheel filenames")
    if (first.samefile(repeat) or not output.is_absolute() or output.resolve() != output
            or not output.parent.is_dir() or os.path.lexists(output)
            or any(path in output.parents for path in (first, repeat))):
        raise ValueError("Use independent inputs and a new separate output directory")


def _read_wheel(path, seen):
    def stamp(row):
        # Reading can update atime. Bind the object, its metadata and nanosecond change times instead.
        return (row.st_dev, row.st_ino, row.st_mode, row.st_nlink, row.st_uid, row.st_gid,
                row.st_size, row.st_mtime_ns, row.st_ctime_ns)

    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected an ordinary wheel")
    key = (info.st_dev, info.st_ino)
    if key in seen or not 0 < info.st_size <= products.LIMIT:
        raise ValueError("Aliased or oversized wheel")
    seen.add(key)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if stamp(os.fstat(stream.fileno())) != stamp(info):
            raise ValueError("Wheel changed before review")
        data = stream.read(products.LIMIT + 1)
        if (stamp(os.fstat(stream.fileno())) != stamp(info) or stamp(path.lstat()) != stamp(info)
                or len(data) != info.st_size):
            raise ValueError("Wheel changed during review")
    return data


def compare(profiles, versions, shared, inputs, first, repeat, output):
    expected = {p["wheel"] for p in profiles.values()}
    _directories(first, repeat, output, expected)
    if (not inputs["payloads_checked"] or inputs["missing"] or profiles.keys() != products.TAGS.keys()
            or len(expected) != len(profiles)):
        raise ValueError("Full material verification is required for a proposal")
    seen, receipts, proposed = set(), {}, {}
    pins = {spec: row["sha256"] for spec, row in inputs["wheels"].items()}
    backend, epoch = shared["build_constraints"]["setuptools"], shared["source_date_epoch"]
    for name, profile in profiles.items():
        filename = profile["wheel"]
        (left, a), (right, b) = [
            products.product(_read_wheel(root / filename, seen), profile, versions, backend, epoch)
            for root in (first, repeat)
        ]
        if left != right:
            raise ValueError("Repeated runtime content differs for " + name)
        proposed[filename] = left
        receipts[name] = {"first": a, "repeat": b, "raw_identical": a["raw_sha256"] == b["raw_sha256"]}
        spec = name + "==" + profile["version"]
        if spec in pins:
            raise ValueError("A locked product cannot be replaced")
        pins[spec] = a["sha256"]
    if set(pins) != {k + "==" + v for k, v in versions.items()} or len(set(pins.values())) != len(pins):
        raise ValueError("Ambiguous or incomplete proposed wheel lock")
    raw = "".join(f"{k} --hash=sha256:{v}\n" for k, v in sorted(pins.items())).encode()
    if len(materials.build.locked_wheel_requirements(raw)) != inputs["packages"]:
        raise ValueError("Wrong wheel count in proposed lock")
    return proposed, raw, receipts


def write_proposal(output, proposed, lock, report, min_free):
    entries = {**proposed, "proposed.lock": lock, "review.json": (json.dumps(report, sort_keys=True) + "\n").encode()}
    if min_free < 0 or shutil.disk_usage(output.parent).free < min_free + sum(map(len, entries.values())) + 1024**2:
        raise ValueError("Insufficient space for a separate proposal")
    output.mkdir(mode=0o700)
    # A partial write is never a completed review. Write the review last.
    for name, data in entries.items():
        target = output / name
        with target.open("xb") as stream:
            stream.write(data)
        if target.read_bytes() != data:
            raise ValueError("Proposal readback differed")


def review(store, commit, *, read, first=None, repeat=None, output=None, min_free=None, verify=False):
    compare_mode = first is not None
    if any((x is not None) != compare_mode for x in (repeat, output, min_free)):
        raise ValueError("Provide both inputs, a new output and a free space reserve together")
    inputs, profiles, shared, pins, versions = inspect(store, read=read, verify=verify or compare_mode)
    result = {k: inputs[k] for k in ("role", "lock_sha256", "catalog_sha256", "source_revision", "packages",
                                     "unique_files", "payloads_checked")}
    image = libero_recipe.inspect(store, read, inputs)
    compiler = libero_toolchain.locked(read)
    result.update(
        schema="sim-platform-libero-product-review.v1", source_commit=commit,
        compiler_archive=compiler["archive"], compiler_provenance_checked=False,
        image_inputs=image,
        python_version=shared["python_version"], source_date_epoch=shared["source_date_epoch"],
        wheel_umask=shared["wheel_umask"], tools={k: {"filename": f, "sha256": h} for k, (f, h) in pins.items()},
        profiles={k: {**{a: b for a, b in p.items() if a != "files"}, "bound_files": len(p["files"])}
                  for k, p in profiles.items()},
        compared=compare_mode, built=False, provenance_verified=False, installed=False, qualified=False,
    )
    if compare_mode:
        proposed, lock, receipts = compare(profiles, versions, shared, inputs, first, repeat, output)
        drafts = libero_recipe.proposal(image, lock)
        proposed.update(drafts)
        result.update(products=receipts, proposed_lock_sha256=sha256(lock).hexdigest(),
                      additional_files={k: sha256(v).hexdigest() for k, v in drafts.items()})
        write_proposal(output, proposed, lock, result, min_free)
    return result


def archive_review(args, commit, read):
    """Review one frozen material chain separately from wheel comparison or publication."""
    if not __package__:
        raise ValueError("Run the archive review with python -m scripts.dev.check_libero_products")
    from . import check_offline_build, offline_oci

    if (args.inputs_sha256 is None or args.verify_diff_ids is None or args.verify_diff_ids <= 0
            or args.scratch_root is None or args.min_free_bytes is None or args.min_free_bytes < 0
            or any(x is not None for x in (args.first, args.repeat, args.output, args.catalog_sha256))):
        raise ValueError("Archive mode needs pinned inputs, a positive tar budget, scratch and a free-space reserve")
    inputs, base = offline_oci.open_inputs(args.inputs, args.inputs_sha256)
    manifest, catalog, chain = check_offline_build.extended_catalog(
        base.root / inputs["material_catalog"], base, args.extend_catalog)
    if (args.scratch_root != args.scratch_root.resolve() or not args.scratch_root.is_dir()
            or shutil.disk_usage(args.scratch_root).free <= args.min_free_bytes):
        raise ValueError("Expected an absolute ordinary scratch directory with sufficient free space")
    with tempfile.TemporaryDirectory(dir=args.scratch_root) as tmp:
        store = materials.MaterialCatalog(manifest, catalog.checksum, Path(tmp))
        result = review(store, commit, read=read, verify=True)
        image = libero_recipe.verify_archive(store, read, result["image_inputs"], result["source_revision"],
                                             inputs["known_bases"], args.verify_diff_ids, args.min_free_bytes)
        result.update(image_inputs=image, inputs_sha256=args.inputs_sha256, catalog_chain=chain,
                      max_tar_bytes=args.verify_diff_ids, materials=store.receipt())
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--material-catalog", type=Path)
    mode.add_argument("--inputs", type=Path, help="Verify the complete archived payloads of a pinned local batch")
    parser.add_argument("--catalog-sha256")
    parser.add_argument("--inputs-sha256")
    parser.add_argument("--extend-catalog", nargs=2, action="append", default=[], metavar=("FILE", "SHA256"))
    parser.add_argument("--verify-diff-ids", type=int, metavar="MAX_TAR_BYTES", help="Per-base expanded layer limit")
    parser.add_argument("--scratch-root", type=Path, help="Existing directory for a disposable offline Git checkout")
    parser.add_argument("--first", type=Path)
    parser.add_argument("--repeat", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--min-free-bytes", type=int)
    args = parser.parse_args(argv)
    try:
        root = materials.build.ROOT
        commit = materials.updates.revision(root, args.commit)

        @lru_cache(maxsize=None)
        def read(path):
            return materials.updates.git(root, "cat-file", "blob", commit + ":" + path.relative_to(root).as_posix())

        if args.inputs is not None:
            result = archive_review(args, commit, read)
        else:
            if (not args.catalog_sha256 or args.extend_catalog or args.inputs_sha256 is not None
                    or args.verify_diff_ids is not None or args.scratch_root is not None):
                raise ValueError("Catalog mode requires --catalog-sha256 and no archive options")
            store = materials.MaterialCatalog(args.material_catalog, args.catalog_sha256, None)
            result = review(store, commit, read=read, first=args.first, repeat=args.repeat, output=args.output,
                            min_free=args.min_free_bytes)
    except (ValueError, KeyError, TypeError, AttributeError, SyntaxError, OSError, BadZipFile, TarError,
            subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
