"""Package a selected batch from a verified installation for project artifact publication."""
import argparse
from collections import Counter
import errno
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from .catalog import BENCHMARKS, ROOT, build_catalog
from .component_source import asset_version
from .files import snapshot_files, visual_bundle
from .published import FULL_SCHEMA, INDEX_BYTES, PREPARED_INDEX_BYTES, SCHEMA


def package_catalog(benchmark, config, project, destination, *, selected=(), panda=None):
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    catalog = build_catalog(benchmark, config, project)
    roots = {root.key: root for root in catalog.pop("roots")}
    selected = set(selected)
    if not selected:
        incomplete = [group["name"] for group in catalog["collections"] if group["status"] not in {"installed", "empty"}]
        if incomplete:
            raise ValueError("Incomplete installation inventory: " + ", ".join(incomplete))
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

        def collect(root, item, **options):
            blobs = {}
            bundle = visual_bundle(root, item, "", contents=blobs, **options)
            for row in bundle["files"]:
                del row["url"]
            return bundle, blobs

        def store(bundle, blobs):
            for row in bundle["files"]:
                path = output / "blobs" / row["sha256"]
                if not path.exists():
                    path.write_bytes(blobs[row["path"]])

        packages = {}
        for item in catalog["assets"]:
            if "scene_definition" in item or item.get("preview_unavailable"):
                continue
            root = roots[item["root"]]
            materials = (roots["robots"].path.parent if not selected and benchmark in {"libero", "robocasa"}
                         and item["format"] == "xml" else None)
            try:
                bundle, blobs = collect(root.path, item, robosuite_assets=materials)
            except (OSError, ValueError, BadZipFile) as exc:
                if selected:
                    raise
                if isinstance(exc, OSError):
                    if exc.errno not in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
                        raise
                    reason = "模型依赖缺失或路径无法在资产目录内解析：" + str(exc.filename or item["path"])
                else:
                    reason = str(exc)
                item["preview_unavailable"] = reason[:350]
                continue
            store(bundle, blobs)
            if bundle.get("texture_aliases"):
                item["reference_unavailable"] = "原始 MJCF 使用上游安装的绝对材质路径。静态查看器已关联固定 robosuite 材质，保存为自建场景资产需先适配该路径。"
            version = asset_version(project, benchmark, root, catalog["source"], snapshot_files(bundle), blobs)
            entry = {"bundle": bundle, "asset_upstream_version": version}
            # Older MJCF/URDF references also pinned available Wavefront display materials.
            if item["format"] in {"xml", "urdf"} and any(path.lower().endswith(".obj") for path in blobs):
                try:
                    display, contents = collect(root.path, item, obj_materials=True, robosuite_assets=materials)
                except (OSError, ValueError):
                    # The native package remains valid when optional display files are unavailable.
                    display = None
                if display is not None and snapshot_files(display) != snapshot_files(bundle):
                    for path, raw_file in blobs.items():
                        if contents.get(path) != raw_file:
                            raise ValueError("Asset changed while collecting its optional display materials")
                    display_version = asset_version(project, benchmark, root, catalog["source"],
                                                    snapshot_files(display), contents)
                    store(display, contents)
                    entry["display_materials"] = {"bundle": display, "asset_upstream_version": display_version}
            packages[item["id"]] = entry
        robot = None
        if panda:
            robot, robot_blobs = collect(Path(panda), {"path": "panda.xml", "format": "mjcf"}, obj_materials=False)
            store(robot, robot_blobs)
        model_batch = selected and all("scene_definition" not in item for item in catalog["assets"])
        index = {**catalog, "schema": SCHEMA if model_batch else FULL_SCHEMA, "packages": packages, "panda": robot}
        raw = json.dumps(index, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > (INDEX_BYTES if model_batch else PREPARED_INDEX_BYTES):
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
