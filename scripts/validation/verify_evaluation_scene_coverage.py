"""Check an unpacked evaluation source against its fixed registry and selectable scenes."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from local_platform.cluster_execution.artifact_store import native_package, robodojo_inputs, robotwin_inputs, source_layout
from local_platform.cluster_execution.artifacts import ordinary
from local_platform.robodojo.layouts import freeze_layout_inventory
from local_platform.simpler_execution import matching


def verify(layout, directory):
    directory = Path(directory).resolve(strict=True)
    definition, runtime = source_layout.registration(layout)

    def read(name, limit):
        path = ordinary(directory, name)
        if not path.is_file() or path.stat().st_size > limit:
            raise ValueError("Invalid evaluation input metadata: " + name)
        return path.read_bytes()

    files = native_package._records(definition, runtime, read)
    for name, (size, _) in files.items():
        path = ordinary(directory, name)
        if not path.is_file() or path.stat().st_size != size:
            raise ValueError("Missing or truncated evaluation input: " + name)

    rows = definition["configurations"]
    benchmark = definition["benchmark_id"]
    result = {"benchmark": benchmark, "layout": layout, "files": len(files), "configurations": len(rows)}
    if benchmark == "libero":
        for row in rows:
            for key in ("initial_states", "task_definition"):
                spec = row[key]
                path = spec["path"].removeprefix("libero/libero/")
                if sha256(read(path, 16 * 1024**2)).hexdigest() != spec["sha256"]:
                    raise ValueError(f'{row["id"]} requires the registered bytes of {path}')
        result["task_and_state_pairs"] = len(rows)
    elif benchmark == "robotwin":
        difficulties = {"easy"}
        if layout == robotwin_inputs.FULL_LAYOUT:
            for split, count in (("seen", 10000), ("unseen", 1000)):
                for idx in range(count):
                    name = f"background_texture/{split}/{idx}.png"
                    if name not in files:
                        raise ValueError("Missing randomized RoboTwin background: " + name)
            clutter = json.loads(read("objects/objaverse/list.json", 8 * 1024**2))
            for group in clutter["item_names"]:
                for item in clutter["list_of_items"][group]:
                    path = f"objects/objaverse/{group}/{item}/textured.obj"
                    if path not in files:
                        raise ValueError("Missing randomized clutter mesh: " + path)
            json.loads(read("objects/same.json", 1024**2))
            difficulties.add("hard")
            result.update(backgrounds=11000, clutter_variants=sum(map(len, clutter["list_of_items"].values())))
        result["configurations"] = sum(row["groups"]["difficulty"] in difficulties for row in rows)
    elif benchmark == "robodojo":
        component = layout.removeprefix(robodojo_inputs.PREFIX)
        authoritative = json.loads(read(f"assets/{component}.installation.json", 16 * 1024**2))
        expected = {f["path"]: f for f in authoritative["files"]}
        candidates = requested = pairs = 0
        configs = [r for r in rows if component == "assets" or r["id"] == "stack_bowls"]
        for row in configs:
            seeds = row.get("eval_seeds", definition["defaults"]["eval_seeds"]) if component == "assets" else [0]
            for seed in seeds:
                inventory = freeze_layout_inventory(directory / "assets/Assets", row["id"], seed, expected_files=expected)
                count = len(inventory["candidates"])
                needed = row.get("episodes", definition["defaults"]["episodes"])
                if count < needed:
                    raise ValueError(f'{row["id"]} / seed {seed} needs {needed} layouts, found {count}')
                pairs += 1
                candidates += count
                requested += needed
        result.update(configurations=len(configs), configuration_seed_pairs=pairs, layouts=candidates, requested=requested)
    elif benchmark == "simpler":
        presets = matching.presets(source_layout.ROOT, rows)
        bridge = json.loads((source_layout.ROOT / "config/evaluation-protocols/simpler-octo-bridge.v1.json").read_bytes())
        overlays = {v["env_kwargs"]["rgb_overlay_path"] for v in presets.values() if v["env_kwargs"].get("rgb_overlay_path")}
        overlays.update(r["rgb_overlay_path"] for r in bridge["configurations"])
        for name in overlays:
            subpath = Path(name).as_posix().removeprefix("ManiSkill2_real2sim/")
            if subpath not in files:
                raise ValueError("Missing SimplerEnv camera overlay: " + subpath)
        result.update(bridge_configurations=len(bridge["configurations"]), overlays=len(overlays))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout")
    parser.add_argument("source_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.layout, args.source_directory), ensure_ascii=False))
