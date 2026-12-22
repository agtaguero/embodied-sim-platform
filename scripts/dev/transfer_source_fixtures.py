"""Preview or transfer the pinned inputs for offline_regression --native-only sources."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from . import build_capability_image as build, regression_source_fixtures as fixtures
from . import transfer_build_inputs as transfer
from .image_materials import MaterialCatalog


def select(root, commit, catalog, libero, fixture):
    # Use the regression reader itself to verify sparse packs, gitlinks, task pairs
    # and the frozen observation. The disposable checkouts never enter the transfer.
    with tempfile.TemporaryDirectory(prefix="source-fixtures-") as tmp:
        checked = fixtures.prepare(root, commit, Path(tmp) / "stage", catalog=catalog, libero=libero, fixture=fixture)

    store = MaterialCatalog(*catalog, scratch=None)
    files, sizes, external = {}, {}, {}

    def include(path, digest, name=None):
        if name is None:
            name = path.relative_to(store.root).as_posix()
        else:
            external[name] = path
        size = path.stat().st_size
        if size <= 0 or sizes.setdefault(digest, size) != size or name in files:
            raise ValueError("Invalid or conflicting source fixture: " + name)
        files[name] = digest
        return name

    manifest = include(catalog[0].absolute(), catalog[1])
    for digest in checked["materials"]["objects"]:
        include(store.blob(digest), digest)
    observation = include(fixture, checked["files"][fixtures.OBSERVATION], Path(fixtures.OBSERVATION).name)
    prefix = f".runtimes/sources/libero-source/{fixtures.LIBERO}/"
    for path, digest in checked["files"].items():
        if path.startswith((prefix + "bddl_files/", prefix + "init_files/")):
            task = path.removeprefix(prefix)
            include(libero / task, digest, "libero/" + task)
    if len(external) != 1 + 2 * 130:
        raise ValueError("Expected one observation and all 130 LIBERO task pairs")

    document = dict(schema="sim-platform-source-fixtures-transfer.v1", source_commit=commit,
                    material_catalog=manifest, materials=checked["materials"], libero="libero", fixture=observation,
                    files=files, object_bytes=sizes, unique_bytes=sum(sizes.values()),
                    logical_bytes=sum(sizes[digest] for digest in files.values()))
    return store.root, document, external


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--libero", type=Path, required=True, help="Directory containing bddl_files and init_files")
    parser.add_argument("--fixture", type=Path, required=True, help="Frozen libero10-task0-init0.npz")
    parser.add_argument("--destination", type=Path, help="New private folder for a materials/ subtree")
    parser.add_argument("--min-free-bytes", type=int)
    parser.add_argument("--selection-sha256", help="Digest from the preview with the same commit and inputs")
    args = parser.parse_args(argv)
    options = (args.destination, args.min_free_bytes, args.selection_sha256)
    if any(x is None for x in options) and not all(x is None for x in options):
        parser.error("Supply destination, min-free-bytes and selection-sha256 together")
    try:
        source, selection, external = select(build.ROOT, args.commit, (args.material_catalog, args.catalog_sha256),
                                             args.libero, args.fixture)
        raw = (json.dumps(selection, sort_keys=True, indent=2) + "\n").encode()
        pin = sha256(raw).hexdigest()
        if args.destination:
            if args.selection_sha256 != pin:
                raise ValueError("Selection changed since preview")
            common = build.git(build.ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")
            if any(args.destination.is_relative_to(path) for path in (common, args.libero.resolve())):
                raise ValueError("Choose a destination outside the Git and LIBERO input directories")
            transfer._transfer(build.ROOT, source, selection, None, raw, args.destination, args.min_free_bytes,
                               generated=external)
    except (AttributeError, KeyError, OSError, RuntimeError, SyntaxError, TypeError, ValueError,
            subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(selection=selection, selection_sha256=pin, copied=args.destination is not None), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
