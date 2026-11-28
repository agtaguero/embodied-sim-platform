"""Package a selected batch from a verified installation for project artifact publication."""
import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .catalog import BENCHMARKS, ROOT, build_catalog
from .component_source import asset_version
from .files import snapshot_files, visual_bundle
from .published import INDEX_BYTES, SCHEMA


def package_catalog(benchmark, config, project, destination, *, selected=(), panda=None):
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    catalog = build_catalog(benchmark, config, project)
    roots = {root.key: root for root in catalog.pop("roots")}
    selected = set(selected)
    if selected:
        catalog["assets"] = [row for row in catalog["assets"] if row["id"] in selected]
        if {row["id"] for row in catalog["assets"]} != selected:
            raise ValueError("Selected assets are missing from the source catalogue")
    if not catalog["assets"]:
        raise ValueError("No installed assets to publish")
    ids = {row["id"] for row in catalog["assets"]}
    for task in catalog["tasks"]:
        task["dependencies"] = [key for key in task["dependencies"] if key in ids]
    counts = Counter(row["collection_id"] for row in catalog["assets"])
    for group in catalog["collections"]:
        count = counts[group["id"]]
        if count != group["asset_count"]:
            group.update(status="partial" if count else "empty", reason="此版本只包含本批已发布的资产")
        group["asset_count"] = count
    with TemporaryDirectory(dir=destination.parent) as scratch:
        output = Path(scratch) / "release"
        (output / "blobs").mkdir(parents=True)

        def package(root, item, **options):
            blobs = {}
            bundle = visual_bundle(root, item, "", contents=blobs, **options)
            for row in bundle["files"]:
                del row["url"]
                path = output / "blobs" / row["sha256"]
                if not path.exists():
                    path.write_bytes(blobs[row["path"]])
            return bundle, blobs

        packages = {}
        for item in catalog["assets"]:
            root = roots[item["root"]]
            bundle, blobs = package(root.path, item)
            version = asset_version(project, benchmark, root, catalog["source"], snapshot_files(bundle), blobs)
            entry = {"bundle": bundle, "asset_upstream_version": version}
            # Older MJCF/URDF references also pinned available Wavefront display materials.
            if item["format"] in {"xml", "urdf"} and any(path.lower().endswith(".obj") for path in blobs):
                try:
                    display, contents = package(root.path, item, obj_materials=True)
                except (OSError, ValueError):
                    # The native package remains valid when optional display files are unavailable.
                    display = None
                if display is not None and snapshot_files(display) != snapshot_files(bundle):
                    for path, raw_file in blobs.items():
                        if contents.get(path) != raw_file:
                            raise ValueError("Asset changed while collecting its optional display materials")
                    display_version = asset_version(project, benchmark, root, catalog["source"],
                                                    snapshot_files(display), contents)
                    entry["display_materials"] = {"bundle": display, "asset_upstream_version": display_version}
            packages[item["id"]] = entry
        robot = package(Path(panda), {"path": "panda.xml", "format": "mjcf"}, obj_materials=False)[0] if panda else None
        index = {**catalog, "schema": SCHEMA, "packages": packages, "panda": robot}
        raw = json.dumps(index, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > INDEX_BYTES:
            raise ValueError("Catalogue index exceeds the read budget")
        (output / "catalog.json").write_bytes(raw)
        output.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", choices=BENCHMARKS)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--source-project", type=Path, default=ROOT)
    parser.add_argument("--runtime-config", type=Path)
    parser.add_argument("--asset", action="append", default=[], help="exact catalogue asset ID (repeatable)")
    parser.add_argument("--panda", type=Path, help="include the Menagerie Panda template from this directory")
    args = parser.parse_args()
    config = json.loads(args.runtime_config.read_bytes()) if args.runtime_config else {}
    package_catalog(args.benchmark, config, args.source_project, args.destination, selected=args.asset, panda=args.panda)


if __name__ == "__main__":
    main()
