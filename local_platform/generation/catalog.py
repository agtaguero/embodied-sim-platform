"""Versioned generation capabilities, independent of evaluation readiness.

The API probes package metadata only. Native simulators remain in workers.
An installed expert is not a published generation capability: real episode
evidence matching its implementation and runtime is required for admission.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import functools
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from local_platform.benchmark_catalog import ACTIVE_BENCHMARKS, manifest
from local_platform.runtime_paths import runtime_python, runtime_source
from .acceptance import admission_display_fields, evidence_meets_minimum

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_PATH = ROOT / "docs/validation/validation-generation-capabilities.json"
SOLVERS = ("PickCube-v1", "PushCube-v1", "StackCube-v1", "PegInsertionSide-v1",
           "PlugCharger-v1", "PlaceSphere-v1", "PullCubeTool-v1", "LiftPegUpright-v1",
           "PullCube-v1", "DrawTriangle-v1", "DrawSVG-v1", "StackPyramid-v1")
MIMICGEN_TASK_BINDINGS = (
    ("CloseFridgeDrawer", "robocasa_mimicgen_close_fridge_drawer", "robocasa-close-fridge-drawer-pretrain-20250821-mimicgen-v1"),
    ("OpenFridgeDrawer", "robocasa_mimicgen_open_fridge_drawer", "robocasa-open-fridge-drawer-pretrain-20250821-mimicgen-v1"),
    ("SlideDishwasherRack", "robocasa_mimicgen_slide_dishwasher_rack", "robocasa-slide-dishwasher-rack-pretrain-20250820-mimicgen-v1"),
    ("SlideOvenRack", "robocasa_mimicgen_slide_oven_rack", "robocasa-slide-oven-rack-pretrain-20250820-mimicgen-v1"),
    ("SlideToasterOvenRack", "robocasa_mimicgen_slide_toaster_oven_rack", "robocasa-slide-toaster-oven-rack-pretrain-20250820-mimicgen-v1"),
    ("OpenOven", "robocasa_mimicgen_open_oven", "robocasa-open-oven-pretrain-20250820-mimicgen-v1"),
    ("CloseOven", "robocasa_mimicgen_close_oven", "robocasa-close-oven-pretrain-20250820-mimicgen-v1"),
    ("OpenToasterOvenDoor", "robocasa_mimicgen_open_toaster_oven_door", "robocasa-open-toaster-oven-door-pretrain-20250820-mimicgen-v1"),
    ("CloseToasterOvenDoor", "robocasa_mimicgen_close_toaster_oven_door", "robocasa-close-toaster-oven-door-pretrain-20250820-mimicgen-v1"),
    ("OpenDishwasher", "robocasa_mimicgen_open_dishwasher", "robocasa-open-dishwasher-pretrain-20250820-mimicgen-v1"),
    ("CloseDishwasher", "robocasa_mimicgen_close_dishwasher", "robocasa-close-dishwasher-pretrain-20250820-mimicgen-v1"),
    ("OpenMicrowave", "robocasa_mimicgen_open_microwave", "robocasa-open-microwave-pretrain-20250819-mimicgen-v1"),
    ("CloseMicrowave", "robocasa_mimicgen_close_microwave", "robocasa-close-microwave-pretrain-20250819-mimicgen-v1"),
    ("OpenStandMixerHead", "robocasa_mimicgen_open_stand_mixer_head", "robocasa-open-stand-mixer-head-pretrain-20250820-mimicgen-v1"),
    ("CloseStandMixerHead", "robocasa_mimicgen_close_stand_mixer_head", "robocasa-close-stand-mixer-head-pretrain-20250820-mimicgen-v1"),
    ("OpenElectricKettleLid", "robocasa_mimicgen_open_electric_kettle_lid", "robocasa-open-electric-kettle-lid-pretrain-20250820-mimicgen-v1"),
    ("CloseElectricKettleLid", "robocasa_mimicgen_close_electric_kettle_lid", "robocasa-close-electric-kettle-lid-pretrain-20250820-mimicgen-v1"),
    ("TurnOnElectricKettle", "robocasa_mimicgen_turn_on_electric_kettle", "robocasa-turn-on-electric-kettle-pretrain-20250820-mimicgen-v1"),
    ("TurnOnSinkFaucet", "robocasa_mimicgen_turn_on_sink_faucet", "robocasa-turn-on-sink-faucet-pretrain-20250819-mimicgen-v1"),
    ("TurnOffSinkFaucet", "robocasa_mimicgen_turn_off_sink_faucet", "robocasa-turn-off-sink-faucet-pretrain-20250819-mimicgen-v1"),
    ("AdjustWaterTemperature", "robocasa_mimicgen_adjust_water_temperature", "robocasa-adjust-water-temperature-pretrain-20250820-mimicgen-v1"),
    ("TurnSinkSpout", "robocasa_mimicgen_turn_sink_spout", "robocasa-turn-sink-spout-pretrain-20250820-mimicgen-v1"),
    ("TurnOnToaster", "robocasa_mimicgen_turn_on_toaster", "robocasa-turn-on-toaster-pretrain-20250820-mimicgen-v1"),
    ("AdjustToasterOvenTemperature", "robocasa_mimicgen_adjust_toaster_oven_temperature", "robocasa-adjust-toaster-oven-temperature-pretrain-20250820-mimicgen-v1"),
    ("TurnOnToasterOven", "robocasa_mimicgen_turn_on_toaster_oven", "robocasa-turn-on-toaster-oven-pretrain-20250820-mimicgen-v1"),
    ("TurnOnMicrowave", "robocasa_mimicgen_turn_on_microwave", "robocasa-turn-on-microwave-pretrain-20250819-mimicgen-v1"),
    ("TurnOffMicrowave", "robocasa_mimicgen_turn_off_microwave", "robocasa-turn-off-microwave-pretrain-20250819-mimicgen-v1"),
    ("TurnOnStove", "robocasa_mimicgen_turn_on_stove", "robocasa-turn-on-stove-pretrain-20250819-mimicgen-v1"),
    ("TurnOffStove", "robocasa_mimicgen_turn_off_stove", "robocasa-turn-off-stove-pretrain-20250819-mimicgen-v1"),
    ("PreheatOven", "robocasa_mimicgen_preheat_oven", "robocasa-preheat-oven-pretrain-20250903-mimicgen-v1"),
    ("OpenBlenderLid", "robocasa_mimicgen_open_blender_lid", "robocasa-open-blender-lid-pretrain-20250822-mimicgen-v1"),
    ("CloseBlenderLid", "robocasa_mimicgen_close_blender_lid", "robocasa-close-blender-lid-pretrain-20250822-mimicgen-v1"),
    ("TurnOnBlender", "robocasa_mimicgen_turn_on_blender", "robocasa-turn-on-blender-pretrain-20250822-mimicgen-v1"),
    ("CoffeeServeMug", "robocasa_mimicgen_coffee_serve_mug", "robocasa-coffee-serve-mug-pretrain-20250819-mimicgen-v1"),
    ("CoffeeSetupMug", "robocasa_mimicgen_coffee_setup_mug", "robocasa-coffee-setup-mug-pretrain-20250819-mimicgen-v1"),
    ("StartCoffeeMachine", "robocasa_mimicgen_start_coffee_machine", "robocasa-start-coffee-machine-pretrain-20250819-mimicgen-v1"),
)
MIMICGEN_TASK_PROVIDERS = frozenset(binding[1] for binding in MIMICGEN_TASK_BINDINGS)
MIMICGEN_DYNAMIC_DOOR_BINDINGS = (
    ("CloseCabinet", "robocasa_mimicgen_close_cabinet", "robocasa-close-cabinet-pretrain-20250819-mimicgen-v1"),
    ("CloseFridge", "robocasa_mimicgen_close_fridge", "robocasa-close-fridge-pretrain-20250819-mimicgen-v1"),
)
MIMICGEN_DYNAMIC_DOOR_PROVIDERS = frozenset(binding[1] for binding in MIMICGEN_DYNAMIC_DOOR_BINDINGS)
MIMICGEN_OPEN_DYNAMIC_DOOR_BINDINGS = (
    ("OpenCabinet", "robocasa_mimicgen_open_cabinet", "robocasa-open-cabinet-pretrain-20250819-mimicgen-v1"),
    ("OpenFridge", "robocasa_mimicgen_open_fridge", "robocasa-open-fridge-pretrain-20250819-mimicgen-v1"),
)
MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS = frozenset(binding[1] for binding in MIMICGEN_OPEN_DYNAMIC_DOOR_BINDINGS)


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def code_identity(provider):
    from .provider_registry import code_identity as provider_identity
    return provider_identity(provider, ROOT)


def runtime_root():
    return Path(os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", str(ROOT)))


@functools.lru_cache(maxsize=32)
def probe(python, packages, source, expected_revision, bucket):
    if not Path(python).is_file() or not os.access(python, os.X_OK):
        return {"available": False, "reason": "生成运行环境尚未安装", "python": python}
    script = """import importlib.metadata as m,json,sys,hashlib
versions={}
for name in json.loads(sys.argv[1]):
 try: versions[name]=m.version(name)
 except m.PackageNotFoundError: versions[name]=None
source_hashes={}
if versions.get('mani-skill'):
 dist=m.distribution('mani-skill')
 for file in dist.files or []:
  if str(file).startswith('mani_skill/') and str(file).endswith('.py'):
   path=dist.locate_file(file)
   if path.is_file(): source_hashes[str(file)]=hashlib.sha256(path.read_bytes()).hexdigest()
result={'python_version':sys.version.split()[0], 'versions':versions}
if source_hashes: result['native_source_sha256']=hashlib.sha256(json.dumps(source_hashes,sort_keys=True).encode()).hexdigest()
if versions.get('mani-skill') and 'h5py' in versions:
 result['maniskill_package_asset_root']=str(m.distribution('mani-skill').locate_file('mani_skill/assets').resolve())
print(json.dumps(result))
"""
    try:
        result = subprocess.run([python, "-c", script, json.dumps(packages)], text=True,
                                capture_output=True, timeout=20)
        if result.returncode:
            raise ValueError("运行时元数据检查失败：" + (result.stderr or result.stdout)[-400:])
        info = json.loads(result.stdout.strip().splitlines()[-1])
        missing = [name for name in packages if not info["versions"].get(name)]
        reason = "缺少生成依赖：" + ", ".join(missing) if missing else ""
        info.update(python=python, source_path=source)
        if expected_revision and not reason:
            revision = subprocess.run(["git", "-C", source, "rev-parse", "HEAD"],
                                      capture_output=True, text=True, timeout=10)
            dirty = subprocess.run(["git", "-C", source, "status", "--porcelain", "--untracked-files=no"],
                                   capture_output=True, text=True, timeout=10)
            if revision.returncode or dirty.returncode or revision.stdout.strip() != expected_revision or dirty.stdout.strip():
                reason = "生成器原生源码与固定版本不一致，或有未提交修改"
            info["source_commit"] = revision.stdout.strip()
        return {**info, "available": not reason, "reason": reason}
    except (ValueError, OSError, IndexError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": str(exc), "python": python}


def _runtime(config, runtime_id, packages, source_benchmark=None):
    root = runtime_root()
    settings = config.get("runtimes", {}).get(runtime_id, {})
    if not isinstance(settings, dict):
        settings = {"python": str(settings)}
    default = runtime_python(root, runtime_id)
    if runtime_id == "generation-mujoco":
        default = root / ".venv/bin/python"
    elif runtime_id == "generation-isaacsim":
        default = runtime_python(root, "isaaclab")
    source = settings.get("source_path", str(runtime_source(root, f"{source_benchmark}-source")) if source_benchmark else "")
    revision = manifest(source_benchmark).get("source", {}).get("revision", "") if source_benchmark else ""
    return probe(str(settings.get("python") or default), tuple(packages), source, revision, int(time.time() / 30))


def _evidence():
    try:
        value = json.loads(EVIDENCE_PATH.read_text())
        return value.get("recipes", {}) if value.get("schema_version") == "generation-capability-evidence.v1" else {}
    except (OSError, ValueError):
        return {}


def _libero_identity_for_request(cache, source_path, runtime_binding):
    """Reuse one current native read per binding, only within this request.

    The source reader hashes three shared asset trees. Repeating that for every
    task does not add an independent admission check. Failures also stay blocked
    for the remainder of this request; the next request always reads again.
    """
    from local_platform.runners.libero import source_identity
    key = (str(source_path), canonical_hash(runtime_binding))
    if key not in cache:
        try:
            cache[key] = (source_identity(source_path), None)
        except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            cache[key] = (None, exc)
    identity, error = cache[key]
    if error is not None:
        raise error
    return deepcopy(identity)


def resolve_recipe(config, recipe_id):
    """Strict selected-recipe read for plan creation and submission only."""
    try:
        value = get_catalog(config, refresh=True, recipe_ids=[recipe_id])
    except ValueError as exc:
        if str(exc) == "Unknown generation recipe: " + recipe_id:
            return None
        raise
    return next((item for item in value["items"] if item["id"] == recipe_id), None)


def get_catalog(config=None, refresh=False, *, recipe_ids=None):
    """Read all capabilities by default, or freshly validate a selected subset.

    Filtering happens before runtime, provider and asset/source validation. The
    same validation path and capability gate apply to every returned recipe.
    """
    if recipe_ids is not None:
        if (not isinstance(recipe_ids, (list, tuple, set, frozenset))
                or any(not isinstance(value, str) or not value for value in recipe_ids)):
            raise ValueError("recipe_ids must be a collection of nonempty recipe IDs")
        recipe_ids = frozenset(recipe_ids)
    from .portable.task import task_identity
    from .source_replay import definitions as source_definitions, source_identity as replay_source_identity
    from .libero_suite_sources import definitions as suite_source_definitions, source_identity as suite_source_identity
    from .libero_registry_sources import definitions as libero_registry_source_definitions, source_identity as registry_source_identity
    config = config or {}
    from . import catalog_identity_cache as catalog_cache
    if refresh:
        probe.cache_clear()
        catalog_cache.CACHE.clear()
    definitions = {
        "maniskill": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "mplib"), None),
        "maniskill_replay": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "mplib", "h5py"), None),
        "maniskill_ppo_ee": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "h5py",
            "pytorch-kinematics", "lxml", "pytorch-seed", "arm-pytorch-utilities", "pyyaml", "matplotlib", "absl-py"), None),
        "maniskill_ppo_two_robot_pick": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "h5py", "transforms3d"), None),
        "maniskill_ppo_anymal_reach": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "h5py", "transforms3d"), None),
        "maniskill_ppo_two_robot_stack": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "h5py", "transforms3d"), None),
        "maniskill_ppo_pusht": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "h5py", "transforms3d"), None),
        "maniskill_ppo_pusht_ee": ("generation-maniskill", ("numpy", "scipy", "mani-skill", "sapien", "torch", "h5py", "transforms3d",
            "pytorch-kinematics", "lxml", "pytorch-seed", "arm-pytorch-utilities", "pyyaml", "matplotlib", "absl-py"), None),
        "robotwin": ("robotwin", ("numpy", "sapien", "torch", "mplib", "nvidia-curobo"), "robotwin"),
        "mujoco": ("generation-mujoco", ("numpy", "mujoco"), None),
        "isaacsim": ("generation-isaacsim", ("numpy", "isaacsim", "mujoco"), None),
        "libero_replay": ("generation-libero", ("numpy", "h5py", "robosuite", "mujoco", "torch"), "libero"),
        "robocasa_replay": ("generation-robocasa", ("numpy", "pyarrow", "pyyaml", "robosuite", "robocasa", "mujoco"), "robocasa"),
        "robocasa_mimicgen": ("generation-robocasa-mimicgen", ("numpy", "numba", "scipy", "pyarrow", "pyyaml", "h5py", "robosuite", "robocasa", "mujoco", "mimicgen", "robomimic", "torch", "torchvision", "diffusers", "transformers"), None),
    }
    def read_runtime(key):
        value = _runtime(config, *definitions[key])
        if key == "robotwin" and value["available"]:
            try:
                from local_platform.runners.robotwin import source_identity
                value["asset_identity"] = source_identity(value["source_path"])["assets"]
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
                value.update(available=False, reason=str(exc))
        return value

    runtime = {}
    if recipe_ids is None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {key: pool.submit(read_runtime, key) for key in definitions}
            runtime = {key: future.result() for key, future in futures.items()}
    evidence = _evidence()
    identities = {}
    libero_native_identities = {}
    items = []
    known_recipe_ids = set()

    def add(recipe, runtime_key):
        known_recipe_ids.add(recipe["id"])
        if recipe_ids is not None and recipe["id"] not in recipe_ids:
            return
        if runtime_key not in runtime:
            runtime[runtime_key] = read_runtime(runtime_key)
        if recipe["provider"] not in identities:
            identities[recipe["provider"]] = code_identity(recipe["provider"])
        execution = {key: value for key, value in runtime[runtime_key].items() if key not in {"available", "reason"}}
        execution.update(code_sha256=identities[recipe["provider"]], runtime_root=str(runtime_root()),
                         asset_root=str(runtime_root() / ".runtimes/assets/maniskill"),
                         cache_root=str(runtime_root() / ".cache"))
        port_reason = ""
        if recipe.get("task_variant") == "native_asset_port.v1":
            from .native_ports.assets import read_manifest
            asset_directory = runtime_root() / ".runtimes/assets/generation-native-ports/maniskill-panda-push-v1"
            try:
                _, asset_sha = catalog_cache.asset_identity(
                    "maniskill-native-port", read_manifest, [asset_directory], execution,
                    trees=[asset_directory], raw_files=[asset_directory / "manifest.json"])
                execution.update(native_port_asset_root=str(asset_directory), native_port_asset_sha256=asset_sha)
            except (ValueError, OSError) as exc:
                port_reason = "原生任务引擎适配资产不可用：" + str(exc)
        if recipe.get("task_variant") == "native_asset_dataset_replay.v1":
            from .robotwin_native_ports.assets import read_manifest
            asset_directory = runtime_root() / ".runtimes/assets/generation-native-ports/robotwin-aloha-stack-v6"
            try:
                _, _, asset_sha = catalog_cache.asset_identity(
                    "robotwin-native-port", read_manifest, [asset_directory], execution,
                    trees=[asset_directory], raw_files=[asset_directory / "manifest.json"])
                execution.update(native_port_asset_root=str(asset_directory), native_port_asset_sha256=asset_sha)
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                port_reason = "原生 Aloha 引擎适配资产不可用：" + str(exc)

        source_reason = ""
        if recipe["method"] == "SOURCE_REPLAY" and recipe.get("source_kind") != "dataset":
            try:
                source_reader = {"libero_suite_source_replay": suite_source_identity,
                                 "libero_registry_source_replay": registry_source_identity}.get(recipe["provider"], replay_source_identity)
                if recipe["provider"] == "maniskill_source_replay_pokecube_joint":
                    from .source_replay_pokecube_joint.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pokecube_pose":
                    from .source_replay_pokecube_pose.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_rollball_pose":
                    from .source_replay_rollball_pose.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pusht_pose":
                    from .source_replay_pusht_pose.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pusht_pos":
                    from .source_replay_pusht_pos.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pullcube_pose":
                    from .source_replay_pullcube_pose.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pullcube_pos":
                    from .source_replay_pullcube_pos.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pullcube_joint":
                    from .source_replay_pullcube_joint.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pushcube_pos":
                    from .source_replay_pushcube_pos.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pushcube_joint":
                    from .source_replay_pushcube_joint.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_liftpeg_joint":
                    from .source_replay_liftpeg_joint.source import source_identity as source_reader
                if recipe["provider"] == "maniskill_source_replay_pushcube_pose":
                    from .source_replay_pushcube_pose.source import source_identity as source_reader
                if recipe["provider"] == "robocasa_source_replay":
                    from .robocasa_sources import source_identity as source_reader
                if recipe["provider"] == "robocasa_registry_source_replay":
                    from .robocasa_registry_sources import source_identity as source_reader
                execution["official_source"] = (catalog_cache.robocasa_source_identity(
                    source_reader, recipe["official_source_id"], runtime_root())
                    if recipe["provider"] in {"robocasa_source_replay", "robocasa_registry_source_replay"} else
                    source_reader(recipe["official_source_id"], runtime_root(), fresh=True))
                if recipe["provider"] in {"libero_source_replay", "libero_suite_source_replay", "libero_registry_source_replay"}:
                    from .libero_software_renderer import identity as software_renderer_identity
                    execution["software_rendering"] = software_renderer_identity()
                if recipe["provider"] in {"robocasa_source_replay", "robocasa_registry_source_replay"}:
                    from .source_replay_robocasa import runtime_identity as robocasa_identity
                    from .robocasa_software_renderer import identity as software_identity
                    execution["robocasa_source_identity"] = robocasa_identity(runtime_root())
                    execution["software_renderer"] = software_identity()
                if recipe["provider"] == "maniskill_source_replay_pokecube_joint":
                    from .source_replay_pokecube_joint.assets import asset_identity
                    execution["pokecube_joint_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pokecube_pose":
                    from .source_replay_pokecube_pose.assets import asset_identity
                    execution["pokecube_pose_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_rollball_pose":
                    from .source_replay_rollball_pose.assets import asset_identity
                    execution["rollball_pose_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pusht_pose":
                    from .source_replay_pusht_pose.assets import asset_identity
                    execution["pusht_pose_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pullcube_pose":
                    from .source_replay_pullcube_pose.assets import asset_identity
                    execution["pullcube_pose_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pullcube_pos":
                    from .source_replay_pullcube_pos.assets import asset_identity
                    execution["pullcube_pos_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pullcube_joint":
                    from .source_replay_pullcube_joint.assets import asset_identity
                    execution["pullcube_joint_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pushcube_pos":
                    from .source_replay_pushcube_pos.assets import asset_identity
                    execution["pushcube_pos_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pushcube_joint":
                    from .source_replay_pushcube_joint.assets import asset_identity
                    execution["pushcube_joint_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_liftpeg_joint":
                    from .source_replay_liftpeg_joint.assets import asset_identity
                    execution["liftpeg_joint_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pushcube_pose":
                    from .source_replay_pushcube_pose.assets import asset_identity
                    execution["pushcube_pose_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["provider"] == "maniskill_source_replay_pusht_pos":
                    from .source_replay_pusht_pos.assets import asset_identity
                    execution["pusht_pos_replay_assets"] = asset_identity(
                        runtime_root(), execution["maniskill_package_asset_root"])
                elif recipe["benchmark_id"] == "maniskill":
                    from .source_replay import physx_library_identity
                    from .source_replay_maniskill_layouts import robot_asset_identity
                    execution["physx_gpu_library"] = physx_library_identity(runtime_root())
                    execution["source_robot_assets"] = robot_asset_identity(execution["official_source"]["source"],
                        execution["asset_root"], execution["maniskill_package_asset_root"])
                if recipe["benchmark_id"] == "libero" and runtime[runtime_key]["available"]:
                    execution["libero_source_identity"] = _libero_identity_for_request(
                        libero_native_identities, execution["source_path"], runtime[runtime_key])
            except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
                source_reason = str(exc)
        if recipe["provider"] == "maniskill_so100_motionplanning":
            try:
                from .native_so100.assets import asset_identity
                execution["so100_native_assets"] = asset_identity(execution["maniskill_package_asset_root"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "SO100 原生专家资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_xarm6_motionplanning":
            try:
                from .native_xarm6.assets import asset_identity
                execution["xarm6_native_assets"] = asset_identity(
                    execution["asset_root"], execution["maniskill_package_asset_root"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "xArm6 原生专家资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo":
            try:
                from .native_ppo.assets import asset_identity
                execution["ppo_native_assets"] = asset_identity(runtime_root(), execution["maniskill_package_asset_root"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_ee":
            try:
                from .native_ppo_ee.assets import asset_identity
                execution["ppo_ee_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 EE PPO 模型或 IK 资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_push":
            try:
                from .native_ppo_push.assets import asset_identity
                execution["ppo_push_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 PushCube PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_pull":
            try:
                from .native_ppo_pull.assets import asset_identity
                execution["ppo_pull_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 PullCube PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_poke":
            try:
                from .native_ppo_poke.assets import asset_identity
                execution["ppo_poke_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 PokeCube PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_roll":
            try:
                from .native_ppo_roll.assets import asset_identity
                execution["ppo_roll_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 RollBall PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_stack":
            try:
                from .native_ppo_stack.assets import asset_identity
                execution["ppo_stack_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 StackCube PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_lift":
            try:
                from .native_ppo_lift.assets import asset_identity
                execution["ppo_lift_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 LiftPegUpright PPO 模型或资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_pusht":
            try:
                from .native_ppo_pusht.assets import asset_identity
                execution["ppo_pusht_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 PushT PPO 模型或 PandaStick 资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_two_robot_pick":
            try:
                from .native_ppo_two_robot_pick.assets import asset_identity
                execution["ppo_two_robot_pick_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 TwoRobotPickCube PPO 模型或双 PandaWristCam 资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_two_robot_stack":
            try:
                from .native_ppo_two_robot_stack.assets import asset_identity
                execution["ppo_two_robot_stack_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 TwoRobotStackCube PPO 模型或双 PandaWristCam 资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_official_ppo_anymal_reach":
            try:
                from .native_ppo_anymal_reach.assets import asset_identity
                execution["ppo_anymal_reach_native_assets"] = asset_identity(
                    runtime_root(), execution["maniskill_package_asset_root"], recipe["control_mode"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "官方 AnymalC-Reach PPO 模型或四足资产不可用：" + str(exc)
        if recipe["provider"] == "maniskill_ycb_geometry":
            try:
                from .native_ycb.assets import asset_identity
                package = Path(execution["maniskill_package_asset_root"]).resolve().parent
                roots = [Path(execution["asset_root"]).resolve() / "data/assets/mani_skill2_ycb",
                         package / "assets/robots/panda", package / "utils/scene_builder/table/assets",
                         package / "utils/building/assets"]
                execution["ycb_native_assets"] = catalog_cache.asset_identity(
                    "maniskill-ycb", asset_identity, [execution["asset_root"], execution["maniskill_package_asset_root"]],
                    execution, trees=roots, raw_files=[roots[0] / "info_pick_v0.json"],
                    files=[Path(execution["maniskill_package_asset_root"]) / "robots/panda/panda_v3.urdf"])
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                source_reason = "YCB 原生专家资产不可用：" + str(exc)
        if recipe["provider"] == "robotwin_adjust_bottle_expert":
            try:
                from .robotwin_adjust_assets import FIELD, asset_identity
                execution[FIELD] = asset_identity(execution["source_path"])
            except (ValueError, OSError, KeyError, TypeError) as exc:
                source_reason = "adjust_bottle 语义资产不可用：" + str(exc)
        official_mimicgen = recipe.get("provider") in ({"robocasa_mimicgen", "robocasa_mimicgen_drawers"} | MIMICGEN_TASK_PROVIDERS | MIMICGEN_DYNAMIC_DOOR_PROVIDERS | MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS)
        if official_mimicgen and runtime[runtime_key]["available"]:
            try:
                if not all(execution.get("versions", {}).get(name) for name in ("mimicgen", "robomimic")):
                    raise ValueError("缺少官方 MimicGen/robomimic 依赖身份")
                if recipe["provider"] in MIMICGEN_OPEN_DYNAMIC_DOOR_PROVIDERS:
                    from .robocasa_mimicgen_open_multi_door_runtime import execution_binding
                    execution.update(execution_binding(runtime_root(), recipe["task_id"]))
                elif recipe["provider"] in MIMICGEN_DYNAMIC_DOOR_PROVIDERS:
                    from .robocasa_mimicgen_multi_door_runtime import execution_binding
                    execution.update(execution_binding(runtime_root(), recipe["task_id"]))
                elif recipe["provider"] in MIMICGEN_TASK_PROVIDERS:
                    from .robocasa_mimicgen_tasks_runtime import execution_binding
                    execution.update(execution_binding(runtime_root(), recipe["task_id"]))
                elif recipe["provider"] == "robocasa_mimicgen_drawers":
                    from .robocasa_mimicgen_drawers_runtime import execution_binding
                    execution.update(execution_binding(runtime_root(), recipe["task_id"]))
                else:
                    from .robocasa_mimicgen_runtime import execution_binding
                    execution.update(execution_binding(runtime_root()))
            except (ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError) as exc:
                source_reason = "官方 MimicGen 输入或版本绑定不可用：" + str(exc)
        fingerprint = canonical_hash({"recipe": recipe, "execution": execution})
        validation = evidence.get(recipe["id"], {})
        validated = (validation.get("identity_sha256") == fingerprint
                     and evidence_meets_minimum(validation, official_mimicgen=official_mimicgen))
        reason = runtime[runtime_key].get("reason", "") or port_reason or source_reason
        if not reason and recipe["benchmark_id"] == "maniskill":
            from local_platform.runners.maniskill import missing_assets, task_metadata
            robots = recipe["robot_id"] if isinstance(recipe["robot_id"], list) else [recipe["robot_id"]]
            if recipe["method"] == "SOURCE_REPLAY" and recipe["provider"] not in {"maniskill_source_replay_pokecube_pose", "maniskill_source_replay_rollball_pose", "maniskill_source_replay_pusht_pose", "maniskill_source_replay_pusht_pos", "maniskill_source_replay_pullcube_pose", "maniskill_source_replay_pullcube_pos", "maniskill_source_replay_pullcube_joint", "maniskill_source_replay_pushcube_pos", "maniskill_source_replay_pushcube_joint", "maniskill_source_replay_pushcube_pose", "maniskill_source_replay_liftpeg_joint"}:
                from .source_replay_maniskill_layouts import native_robots
                robots = native_robots(execution["official_source"]["source"])
            missing = sorted({asset for robot in robots for asset in
                              missing_assets(task_metadata(recipe["task_id"]), runtime_root() / ".runtimes/assets/maniskill", robot)})
            if missing:
                reason = "缺少生成资产：" + ", ".join(missing)
        if not reason and recipe["benchmark_id"] == "robotwin" and recipe.get("task_variant") != "native_asset_dataset_replay.v1":
            from local_platform.runners.robotwin import asset_reason
            task = next(task for task in manifest("robotwin")["tasks"] if task["id"] == recipe["task_id"])
            reason = asset_reason(Path(execution["source_path"]), task, recipe["robotwin_task_config"])
        if not reason and not validated:
            reason = "该任务／方法／后端尚未完成当前版本的完整轨迹生成验收"
        items.append({**recipe, "execution": execution, "identity_sha256": fingerprint,
                      **({"source_episode_count": len(execution.get("official_source", {}).get("episodes", []))}
                         if recipe["method"] == "SOURCE_REPLAY" and recipe.get("source_kind") != "dataset" else {}),
                      **({"source_episode_count": len(execution.get("mimicgen_input", {}).get("selected_episodes", []))}
                         if official_mimicgen else {}),
                      "available": not reason, "reason": reason,
                      "validation_status": ("validated_partial" if validation.get("status") == "accepted_partial" else "validated") if validated and not reason else
                          "dependencies_checked" if runtime[runtime_key]["available"] else "missing_runtime",
                      **(admission_display_fields(validation) if validated else {}),
                      "validation_evidence": validation if validated else None})

    task_map = {task["id"]: task for task in manifest("maniskill")["tasks"]}
    for task in SOLVERS:
        if task not in task_map:
            continue
        add({"id": f"maniskill.{task}.script.v1", "name": f"{task} · 原生运动规划",
             "benchmark_id": "maniskill", "task_id": task, "backend_id": "sapien",
             "method": "SCRIPT_PLANNER", "provider": "maniskill_motionplanning", "release": "1.0.0",
             "robot_id": task_map[task]["default_robot"], "control_mode": "pd_joint_pos", "sampling_preset": "native_initial_state",
             "description": "固定 Panda 原生规划器；采集真实 RGB、状态与每个控制周期的实际关节命令。"}, "maniskill")
    add({"id": "maniskill.PickCubeSO100-v1.script.v1", "name": "PickCubeSO100-v1 · 原生运动规划",
         "benchmark_id": "maniskill", "task_id": "PickCubeSO100-v1", "backend_id": "sapien",
         "method": "SCRIPT_PLANNER", "provider": "maniskill_so100_motionplanning", "release": "1.0.0",
         "robot_id": "so100", "control_mode": "pd_joint_pos", "sampling_preset": "native_initial_state",
         "description": "固定 SO100 官方专家；六维绝对关节角命令、原生成功判定与真实 RGB/T+1 状态。"}, "maniskill_replay")
    from .native_xarm6.assets import SOLVERS as XARM6_SOLVERS
    for task in XARM6_SOLVERS:
        add({"id": f"maniskill.{task}.xarm6_robotiq.script.v1", "name": f"{task} · xArm6 原生运动规划",
             "benchmark_id": "maniskill", "task_id": task, "backend_id": "sapien",
             "method": "SCRIPT_PLANNER", "provider": "maniskill_xarm6_motionplanning", "release": "1.0.0",
             "robot_id": "xarm6_robotiq", "control_mode": "pd_joint_pos", "sampling_preset": "native_initial_state",
             "description": "固定 xArm6/Robotiq 官方规划器；七维原始关节角、真实 RGB 与完整终止状态。"}, "maniskill_replay")
    add({"id": "maniskill.PickCube-v1.panda.ppo.pd_joint_delta_pos.v1", "name": "PickCube-v1 · 官方 PPO 策略",
         "benchmark_id": "maniskill", "task_id": "PickCube-v1", "backend_id": "sapien",
         "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo", "release": "1.0.0",
         "robot_id": "panda", "control_mode": "pd_joint_delta_pos", "sampling_preset": "native_initial_state",
         "description": "固定官方 PPO 权重与原网络；GPU 单环境 state 策略推理、真实 RGB 和每步归一化关节命令。"}, "maniskill_replay")
    from .native_ppo_ee.assets import MODES as PPO_EE_MODES
    for mode, binding in PPO_EE_MODES.items():
        add({"id": binding["recipe_id"], "name": f"PickCube-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "PickCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_ee", "release": "1.0.0",
             "robot_id": "panda", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方末端控制 PPO；GPU state 策略与原生 IK，原始 actor 命令及真实终止轨迹。"}, "maniskill_ppo_ee")
    from .native_ppo_push.assets import MODES as PPO_PUSH_MODES
    for mode, binding in PPO_PUSH_MODES.items():
        add({"id": binding["recipe_id"], "name": f"PushCube-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "PushCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_push", "release": "1.0.0",
             "robot_id": "panda", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 PushCube PPO；35 维原生 state、GPU 单环境、原始策略动作与真实终止轨迹。"},
            "maniskill_replay" if mode == "pd_joint_delta_pos" else "maniskill_ppo_ee")
    from .native_ppo_pull.assets import MODES as PPO_PULL_MODES
    for mode, binding in PPO_PULL_MODES.items():
        add({"id": binding["recipe_id"], "name": f"PullCube-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "PullCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_pull", "release": "1.0.0",
             "robot_id": "panda", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 PullCube PPO；35 维原生 state、GPU 单环境、原始策略动作与真实终止轨迹。"},
            "maniskill_replay" if mode == "pd_joint_delta_pos" else "maniskill_ppo_ee")
    from .native_ppo_poke.assets import MODES as PPO_POKE_MODES
    for mode, binding in PPO_POKE_MODES.items():
        add({"id": binding["recipe_id"], "name": f"PokeCube-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "PokeCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_poke", "release": "1.0.0",
             "robot_id": "panda", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 PokeCube PPO；54 维原生 state、GPU 单环境、原始策略动作与真实终止轨迹。"},
            "maniskill_replay" if mode == "pd_joint_delta_pos" else "maniskill_ppo_ee")
    from .native_ppo_roll.assets import MODES as PPO_ROLL_MODES
    for mode, binding in PPO_ROLL_MODES.items():
        add({"id": binding["recipe_id"], "name": f"RollBall-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "RollBall-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_roll", "release": "1.0.0",
             "robot_id": "panda", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 RollBall PPO；44 维原生 state、GPU 单环境、80 步时域、原始策略动作与真实终止轨迹。"},
            "maniskill_replay" if mode == "pd_joint_delta_pos" else "maniskill_ppo_ee")
    from .native_ppo_stack.assets import MODES as PPO_STACK_MODES
    for mode, binding in PPO_STACK_MODES.items():
        add({"id": binding["recipe_id"], "name": f"StackCube-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "StackCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_stack", "release": "1.0.0",
             "robot_id": "panda_wristcam", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 StackCube PPO；48 维原生 state、GPU 单环境、50 步时域、双相机、原始策略动作与真实终止轨迹。"},
            "maniskill_replay" if mode == "pd_joint_delta_pos" else "maniskill_ppo_ee")
    from .native_ppo_lift.assets import MODES as PPO_LIFT_MODES
    for mode, binding in PPO_LIFT_MODES.items():
        add({"id": binding["recipe_id"], "name": f"LiftPegUpright-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "LiftPegUpright-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_lift", "release": "1.0.0",
             "robot_id": "panda", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 LiftPegUpright PPO；32 维原生 state、GPU 单环境、50 步时域、原始策略动作与真实终止轨迹。"},
            "maniskill_replay" if mode == "pd_joint_delta_pos" else "maniskill_ppo_ee")
    from .native_ppo_pusht.assets import MODES as PPO_PUSHT_MODES
    for mode, binding in PPO_PUSHT_MODES.items():
        add({"id": binding["recipe_id"], "name": f"PushT-v1 · 官方 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "PushT-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_pusht", "release": "1.0.0",
             "robot_id": "panda_stick", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方 PushT PPO；31 维原生 state、七关节 PandaStick、GPU 单环境、100 步时域、原始策略动作与真实终止轨迹。"},
            "maniskill_ppo_pusht" if mode == "pd_joint_delta_pos" else "maniskill_ppo_pusht_ee")
    from .native_ppo_two_robot_pick.assets import MODES as PPO_TWO_ROBOT_PICK_MODES
    for mode, binding in PPO_TWO_ROBOT_PICK_MODES.items():
        add({"id": binding["recipe_id"], "name": f"TwoRobotPickCube-v1 · 官方双臂 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "TwoRobotPickCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_two_robot_pick", "release": "1.0.0",
             "robot_id": ["panda_wristcam", "panda_wristcam"], "control_mode": mode,
             "sampling_preset": "native_initial_state",
             "description": "固定官方双臂 PPO；66 维原生 state、16 维原始策略动作、GPU 单环境、100 步时域、三相机与真实终止轨迹。"},
            "maniskill_ppo_two_robot_pick")
    from .native_ppo_two_robot_stack.assets import MODES as PPO_TWO_ROBOT_STACK_MODES
    for mode, binding in PPO_TWO_ROBOT_STACK_MODES.items():
        add({"id": binding["recipe_id"], "name": f"TwoRobotStackCube-v1 · 官方双臂 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "TwoRobotStackCube-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_two_robot_stack", "release": "1.0.0",
             "robot_id": ["panda_wristcam", "panda_wristcam"], "control_mode": mode,
             "sampling_preset": "native_initial_state",
             "description": "固定官方双臂 PPO；76 维原生 state、16 维原始策略动作、GPU 单环境、100 步时域、三相机与真实终止轨迹。"},
            "maniskill_ppo_two_robot_stack")
    from .native_ppo_anymal_reach.assets import MODES as PPO_ANYMAL_REACH_MODES
    for mode, binding in PPO_ANYMAL_REACH_MODES.items():
        add({"id": binding["recipe_id"], "name": f"AnymalC-Reach-v1 · 官方四足 PPO · {mode}",
             "benchmark_id": "maniskill", "task_id": "AnymalC-Reach-v1", "backend_id": "sapien",
             "method": "POLICY_ROLLOUT", "provider": "maniskill_official_ppo_anymal_reach", "release": "1.0.0",
             "robot_id": "anymal_c", "control_mode": mode, "sampling_preset": "native_initial_state",
             "description": "固定官方四足 PPO；35 维原生 state、12 维原始关节动作、GPU 单环境、200 步时域、根节点相机与原生到达判据。"},
            "maniskill_ppo_anymal_reach")
    add({"id": "maniskill.PickSingleYCB-v1.geometry.v1", "name": "PickSingleYCB-v1 · 几何规划",
         "benchmark_id": "maniskill", "task_id": "PickSingleYCB-v1", "backend_id": "sapien",
         "method": "SCRIPT_PLANNER", "provider": "maniskill_ycb_geometry", "release": "1.0.0",
         "robot_id": "panda_wristcam", "control_mode": "pd_joint_pos", "sampling_preset": "native_initial_state",
         "description": "本地几何脚本使用固定 Panda 规划原语；保留原生 YCB 物体采样、腕部相机、控制和成功条件。"}, "maniskill_replay")
    for task in manifest("robotwin")["tasks"]:
        for variant in ("clean", "randomized"):
            semantic = variant == "randomized" and task["id"] in {"move_playingcard_away", "place_container_plate"}
            add({"id": f"robotwin.{task['id']}.{variant}.script.v1", "name": f"{task['name']} · {variant}",
                 "benchmark_id": "robotwin", "task_id": task["id"], "backend_id": "sapien",
                 "method": "SCRIPT_PLANNER",
                 "provider": ("robotwin_semantic_roles_expert" if semantic else
                              "robotwin_adjust_bottle_expert" if task["id"] == "adjust_bottle" else "robotwin_expert"),
                 "release": "1.1.0" if task["id"] == "adjust_bottle" or semantic else "1.0.0",
                 "robot_id": "aloha-agilex", "control_mode": "native_dense_joint_position_velocity",
                 "sampling_preset": variant, "robotwin_task_config": variant,
                 "description": "原生双臂专家；分别保存实际驱动命令和测量状态，保留全部物理子步。"}, "robotwin")
    for backend in ("mujoco", "isaacsim"):
        for method in ("SCRIPT_PLANNER", "DEMO_AUGMENT"):
            add({"id": f"portable.panda_push_cube.{backend}.{method.lower()}.v1",
                 "name": f"Panda 推方块 · {backend} · {'脚本生成' if method == 'SCRIPT_PLANNER' else '示范扩增'}",
                 "benchmark_id": "portable", "task_id": "portable_panda_push_cube_v1", "backend_id": backend,
                 "method": method, "provider": f"portable_{backend}", "release": "1.0.0",
                 "robot_id": "panda_7dof_primitive_pusher_v1", "control_mode": "joint_position", "sampling_preset": "object_xy",
                 "task_spec_sha256": task_identity(),
                 "source_transfer_policy": "SAME_BINDING", "source_required_fields":
                    ["command__ee_target_world_m", "obs__joint_position_rad", "state__cube_position_m", "state__tcp_position_m"] if method == "DEMO_AUGMENT" else [],
                 "description": "同一 Panda 运动链、简化碰撞几何和质量参数的推物体任务；独立任务，不等同于官方机器人资产或 Benchmark 成绩。"}, backend)

    for task, goal in (("PushCube-v1", "goal_region"), ("PickCube-v1", "goal_site")):
        add({"id": f"maniskill.{task}.augment.v1", "name": f"{task} · 原生示范扩增",
             "benchmark_id": "maniskill", "task_id": task, "backend_id": "sapien",
             "method": "DEMO_AUGMENT", "provider": "maniskill_native_augmentation", "release": "1.0.0",
             "robot_id": "panda", "control_mode": "pd_joint_pos", "sampling_preset": "source_object_goal_xy",
             "source_transfer_policy": "SAME_BINDING", "source_adapter": "maniskill-panda-object-frame-fk.v1",
             "source_required_fields": ["command__environment_action", "obs__qpos", "state__articulations_panda",
                                        "state__actors_cube", "state__actors_" + goal],
             "description": "从同任务真实示范派生末端目标，按对象/目标参考系分段平移并执行原生 FK/IK；保留源家族和划分。"}, "maniskill")

    for backend in ("mujoco", "isaacsim"):
        add({"id": f"maniskill.PushCube-v1.{backend}.port.v1", "name": f"PushCube-v1 · 原版资产 {backend} 适配",
             "benchmark_id": "maniskill", "task_id": "PushCube-v1", "backend_id": backend,
             "method": "SCRIPT_PLANNER", "provider": "maniskill_native_port_" + backend, "release": "1.0.0",
             "robot_id": "panda", "control_mode": "pd_joint_pos", "sampling_preset": "native_initial_state_support",
             "task_variant": "native_asset_port.v1", "official_benchmark_score": False,
             "description": "使用 ManiSkill 原版 Panda 资产、初始状态范围、控制语义及成功判据；各引擎物理与渲染、适配规划器分别验收，不等同于官方 SAPIEN 成绩。"}, backend)

    for backend, label in (("mujoco", "MuJoCo"), ("isaacsim", "Isaac Sim")):
        add({"id": f"robotwin.stack_blocks_two.clean.{backend}.port_replay.v1",
             "name": f"Stack blocks two · 原版资产 {label} 示范重放", "benchmark_id": "robotwin",
             "task_id": "stack_blocks_two", "backend_id": backend, "robot_id": "aloha-agilex",
             "method": "SOURCE_REPLAY", "source_kind": "dataset", "provider": "robotwin_native_port_" + backend,
             "release": "1.0.0", "control_mode": "native_dense_joint_position_velocity",
             "sampling_preset": "finite_native_dataset", "robotwin_task_config": "clean",
             "task_variant": "native_asset_dataset_replay.v1", "official_benchmark_score": False,
             "source_transfer_policy": "REGISTERED_NATIVE_PORT", "source_adapter": "robotwin-native-dense-replay.v1",
             "source_required_fields": ["command__joint_drive_position", "command__joint_drive_velocity",
                "command__feedforward_force", "command__valid_substeps", "command__gripper_normalized",
                "state__object_pose_world_wxyz", "state__object_velocity_world", "state__robot_base_pose_wxyz",
                "obs__joint_position", "obs__joint_velocity"],
             "description": f"使用原版 Aloha 资产，单次恢复已验证原生扩增示范初态，重放原始 38 关节位置/速度驱动；重新记录 {label} 物理状态与 RGB。源轨迹有限且不重复，不扩增场景，不等同于官方专家成绩。"}, backend)

    from .robocasa_sources import definitions as robocasa_source_definitions
    from .robocasa_registry_sources import definitions as registry_source_definitions
    sources = [(source, source["benchmark_id"] + "_source_replay") for source in source_definitions()]
    sources += [(source, "libero_suite_source_replay") for source in suite_source_definitions()]
    sources += [(source, "robocasa_source_replay") for source in robocasa_source_definitions()]
    sources += [(source, "robocasa_registry_source_replay") for source in registry_source_definitions()]
    sources += [(source, "libero_registry_source_replay") for source in libero_registry_source_definitions()]
    from .source_replay_pokecube_joint.source import definitions as pokecube_joint_sources
    sources += [(source, "maniskill_source_replay_pokecube_joint") for source in pokecube_joint_sources()]
    from .source_replay_pokecube_pose.source import definitions as pokecube_pose_sources
    sources += [(source, "maniskill_source_replay_pokecube_pose") for source in pokecube_pose_sources()]
    from .source_replay_rollball_pose.source import definitions as rollball_pose_sources
    sources += [(source, "maniskill_source_replay_rollball_pose") for source in rollball_pose_sources()]
    from .source_replay_pusht_pose.source import definitions as pusht_pose_sources
    sources += [(source, "maniskill_source_replay_pusht_pose") for source in pusht_pose_sources()]
    from .source_replay_pusht_pos.source import definitions as pusht_pos_sources
    sources += [(source, "maniskill_source_replay_pusht_pos") for source in pusht_pos_sources()]
    from .source_replay_pullcube_pose.source import definitions as pullcube_pose_sources
    sources += [(source, "maniskill_source_replay_pullcube_pose") for source in pullcube_pose_sources()]
    from .source_replay_pullcube_pos.source import definitions as pullcube_pos_sources
    sources += [(source, "maniskill_source_replay_pullcube_pos") for source in pullcube_pos_sources()]
    from .source_replay_pullcube_joint.source import definitions as pullcube_joint_sources
    sources += [(source, "maniskill_source_replay_pullcube_joint") for source in pullcube_joint_sources()]
    from .source_replay_pushcube_pos.source import definitions as pushcube_pos_sources
    sources += [(source, "maniskill_source_replay_pushcube_pos") for source in pushcube_pos_sources()]
    from .source_replay_pushcube_joint.source import definitions as pushcube_joint_sources
    sources += [(source, "maniskill_source_replay_pushcube_joint") for source in pushcube_joint_sources()]
    from .source_replay_liftpeg_joint.source import definitions as liftpeg_joint_sources
    sources += [(source, "maniskill_source_replay_liftpeg_joint") for source in liftpeg_joint_sources()]
    from .source_replay_pushcube_pose.source import definitions as pushcube_pose_sources
    sources += [(source, "maniskill_source_replay_pushcube_pose") for source in pushcube_pose_sources()]
    for source, provider in sources:
        benchmark = source["benchmark_id"]
        recipe_id = f"{benchmark}.{source['task_id'].replace('/', '.')}.source_replay.v1"
        recipe_name = f"{source['task_id']} · 官方示范重放"
        if provider in {"maniskill_source_replay_pokecube_joint", "maniskill_source_replay_pokecube_pose", "maniskill_source_replay_rollball_pose", "maniskill_source_replay_pusht_pose", "maniskill_source_replay_pusht_pos", "maniskill_source_replay_pullcube_pose", "maniskill_source_replay_pullcube_pos", "maniskill_source_replay_pullcube_joint", "maniskill_source_replay_pushcube_pos", "maniskill_source_replay_pushcube_joint", "maniskill_source_replay_pushcube_pose", "maniskill_source_replay_liftpeg_joint"}:
            recipe_id = source["recipe_id"]
            recipe_name += " · " + source["control_mode"]
        if provider == "robocasa_registry_source_replay":
            recipe_id = f"robocasa.{source['task_id']}.source_replay.registry.v1"
        add({"id": recipe_id,
             "name": recipe_name, "benchmark_id": benchmark,
             "task_id": source["task_id"], "backend_id": "sapien" if benchmark == "maniskill" else "mujoco",
             "method": "SOURCE_REPLAY", "provider": provider, "release": "1.0.0",
             "robot_id": source["robot_id"], "control_mode": source["control_mode"],
             "sampling_preset": "fixed_source_episode", "official_source_id": source["id"],
             "description": "固定摘要的官方示范：仅恢复初始状态一次、执行原始动作并重新记录 RGB/T+1 状态和原生成功判定；有限源重放，不是新场景扩增。"},
            "maniskill_ppo_pusht_ee" if provider in {"maniskill_source_replay_pusht_pose", "maniskill_source_replay_pusht_pos"} else
            "maniskill_ppo_ee" if provider in {"maniskill_source_replay_pokecube_pose", "maniskill_source_replay_rollball_pose", "maniskill_source_replay_pullcube_pose", "maniskill_source_replay_pullcube_pos", "maniskill_source_replay_pushcube_pos", "maniskill_source_replay_pushcube_pose"} else
            "maniskill_replay" if benchmark == "maniskill" else "robocasa_replay" if benchmark == "robocasa" else "libero_replay")

    add({"id": "robotwin.stack_blocks_two.clean.augment.v1", "name": "Stack blocks two · 原生示范扩增",
         "benchmark_id": "robotwin", "task_id": "stack_blocks_two", "backend_id": "sapien",
         "method": "DEMO_AUGMENT", "provider": "robotwin_native_augmentation", "release": "1.0.0",
         "robot_id": "aloha-agilex", "control_mode": "native_dense_joint_position_velocity",
         "sampling_preset": "source_stack_xy", "robotwin_task_config": "clean",
         "source_transfer_policy": "SAME_BINDING", "source_adapter": "robotwin-stack-blocks-two-dense-fk.v1",
         "source_required_fields": ["command__joint_drive_position", "command__joint_drive_velocity", "command__feedforward_force",
                                    "command__valid_substeps", "obs__joint_position", "obs__joint_velocity",
                                    "state__actor_pose_wxyz", "state__robot_base_pose_wxyz"],
         "description": "核对原生源初态和对象句柄，逐物理子步派生双臂 FK/IK 目标；保留全关节驱动、夹爪和源家族。"}, "robotwin")

    add({"id": "robocasa.PickPlaceCounterToSink.mimicgen.v1",
         "name": "PickPlaceCounterToSink · 官方 MimicGen",
         "benchmark_id": "robocasa", "task_id": "PickPlaceCounterToSink", "backend_id": "mujoco",
         "method": "DEMO_AUGMENT", "source_kind": "official", "provider": "robocasa_mimicgen", "release": "1.0.0",
         "robot_id": "PandaOmron", "control_mode": "HYBRID_MOBILE_BASE_OSC_POSE",
         "sampling_preset": "official_pretrain_mimicgen",
         "official_source_id": "robocasa-counter-to-sink-pretrain-20250819-bootstrap-v2",
         "description": "固定官方源池，经官方子任务标注和 MimicGen 模板生成预训练场景；沿用官方成功判据及源家族划分。"}, "robocasa_mimicgen")

    for task_id, source_id in (
            ("OpenDrawer", "robocasa-open-drawer-pretrain-20250819-registry-v1"),
            ("CloseDrawer", "robocasa-close-drawer-pretrain-20250819-registry-v1")):
        add({"id": f"robocasa.{task_id}.mimicgen.v1", "name": f"{task_id} · 官方 MimicGen",
             "benchmark_id": "robocasa", "task_id": task_id, "backend_id": "mujoco",
             "method": "DEMO_AUGMENT", "source_kind": "official", "provider": "robocasa_mimicgen_drawers", "release": "1.0.0",
             "robot_id": "PandaOmron", "control_mode": "HYBRID_MOBILE_BASE_OSC_POSE",
             "sampling_preset": "official_pretrain_mimicgen", "official_source_id": source_id,
             "description": "固定官方源池与同名 MimicGen 模板；保持官方控制、子任务和成功判据，分别验收后开放。"}, "robocasa_mimicgen")

    for task_id, provider, source_id in (*MIMICGEN_TASK_BINDINGS, *MIMICGEN_DYNAMIC_DOOR_BINDINGS, *MIMICGEN_OPEN_DYNAMIC_DOOR_BINDINGS):
        add({"id": f"robocasa.{task_id}.mimicgen.v1", "name": f"{task_id} · 官方 MimicGen",
             "benchmark_id": "robocasa", "task_id": task_id, "backend_id": "mujoco",
             "method": "DEMO_AUGMENT", "source_kind": "official", "provider": provider, "release": "1.0.0",
             "robot_id": "PandaOmron", "control_mode": "HYBRID_MOBILE_BASE_OSC_POSE",
             "sampling_preset": "official_pretrain_mimicgen", "official_source_id": source_id,
             "description": "固定官方源池与同名 MimicGen 模板；保持官方控制、子任务和成功判据，分别验收后开放。"}, "robocasa_mimicgen")

    if recipe_ids is not None and recipe_ids - known_recipe_ids:
        raise ValueError("Unknown generation recipe: " + ", ".join(sorted(recipe_ids - known_recipe_ids)))

    coverage = []
    for benchmark in ACTIVE_BENCHMARKS:
        tasks = manifest(benchmark)["tasks"]
        recipes = [item for item in items if item["benchmark_id"] == benchmark]
        available = [item for item in recipes if item["available"]]
        coverage.append({"benchmark_id": benchmark, "total_tasks": len(tasks),
                         "implemented_script_tasks": len({item["task_id"] for item in recipes if item["method"] == "SCRIPT_PLANNER"}),
                         "validated_script_tasks": len({item["task_id"] for item in available if item["method"] == "SCRIPT_PLANNER"}),
                         "implemented_policy_tasks": len({item["task_id"] for item in recipes if item["method"] == "POLICY_ROLLOUT"}),
                         "validated_policy_tasks": len({item["task_id"] for item in available if item["method"] == "POLICY_ROLLOUT"}),
                         "validated_augmentation_tasks": len({item["task_id"] for item in available if item["method"] == "DEMO_AUGMENT"}),
                         "implemented_source_replay_tasks": len({item["task_id"] for item in recipes if item["method"] == "SOURCE_REPLAY"}),
                         "validated_source_replay_tasks": len({item["task_id"] for item in available if item["method"] == "SOURCE_REPLAY"}),
                         "remaining_reason": "人工示范扩增和跨引擎绑定须逐任务实现并验收；原生任务可评测不表示可合成。"})
    return {"items": items, "coverage": coverage, "schema_version": "generation-catalog.v1"}
