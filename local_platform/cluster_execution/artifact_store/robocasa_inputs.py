"""Data-only bindings shared by the RoboCasa packager, controller and Pod initializer."""
import json
from pathlib import PurePosixPath
import re

from local_platform.robocasa_assets import MANIFEST, TREES
from ..artifacts import ordinary, relative


TASKS = "config/generation/robocasa-mimicgen-tasks"
# The controller must validate provider ownership without importing a generation worker.
DOOR_PROVIDERS = {
    "CloseFridge": ("robocasa_mimicgen_close_fridge", "robocasa_mimicgen_multi_door"),
    "CloseCabinet": ("robocasa_mimicgen_close_cabinet", "robocasa_mimicgen_multi_door"),
    "OpenFridge": ("robocasa_mimicgen_open_fridge", "robocasa_mimicgen_open_multi_door"),
    "OpenCabinet": ("robocasa_mimicgen_open_cabinet", "robocasa_mimicgen_open_multi_door"),
}
SINK = "PickPlaceCounterToSink"
DRAWERS = ("OpenDrawer", "CloseDrawer")
# These three providers predate the per-task registry. Their original source IDs
# also occur in the generation catalog; a task-name match alone is ambiguous.
DEDICATED = {
    SINK: "robocasa-counter-to-sink-pretrain-20250819-bootstrap-v2",
    "OpenDrawer": "robocasa-open-drawer-pretrain-20250819-registry-v1",
    "CloseDrawer": "robocasa-close-drawer-pretrain-20250819-registry-v1",
}


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field in native source registration")
        result[key] = value
    return result


def _read(root, path):
    value = json.loads(ordinary(root, path).read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(value, dict):
        raise ValueError("Invalid registered native mount configuration")
    return value


def _checksum(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _task_provider(key):
    return "robocasa_mimicgen_" + re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower()


def mount_paths(definition, task):
    source_id = definition["source"].get("id")
    if not isinstance(source_id, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", source_id):
        raise ValueError("Invalid registered native source ID")
    prepared_root = PurePosixPath(relative(task.get("input_provenance"))).parent.parent
    source_root = PurePosixPath(".local-data/generation-inputs/robocasa-mimicgen-tasks") / source_id
    # Earlier PickPlace definitions bind both artifacts directly below the source ID.
    # Accept only that exact registered pair, never arbitrary descendants or fallback paths.
    key = definition.get("task_id")
    direct = (prepared_root == source_root and isinstance(key, str)
              and key != SINK and re.fullmatch(r"PickPlace[A-Za-z0-9]+", key)
              and definition.get("official_task_name") == definition["source"].get("task_id") == key
              and task.get("recipe_id") == f"robocasa.{key}.mimicgen.v1"
              and task.get("provider_id") == _task_provider(key)
              and _checksum(task.get("input_sha256"))
              and task["prepared"].get("source_input_sha256") == task["input_sha256"])
    if ((prepared_root.parent != source_root and not direct)
            or str(prepared_root / "input/provenance.json") != task["input_provenance"]
            or str(prepared_root / "prepared.hdf5") != task["prepared"].get("path")):
        raise ValueError("Configured native preparation does not have its registered layout")
    return {"demonstrations": ".local-data/source-replay/" + source_id,
            "prepared": str(prepared_root), "inventory": str(PurePosixPath(MANIFEST).parent), **TREES}


def _provider(root, provider_id, module_name, task_files, required_files):
    provider = _read(root, f"local_platform/generation/providers/{provider_id}.json")
    sources = provider.get("sources")
    required = {"schema_version", "id", "module", "sources", "resource_mode"}
    if (not required <= provider.keys() <= required | {"catalog"}
            or provider["schema_version"] != "generation-provider.v1" or provider["id"] != provider_id
            or provider["module"] != module_name or provider["resource_mode"] not in {"gpu", "cpu_shared"}
            or not isinstance(provider.get("catalog", {}), dict) or not isinstance(sources, list) or len(sources) > 64
            or any(not isinstance(p, str) or len(p) > 240 for p in sources) or len(sources) != len(set(sources))
            or not required_files.issubset(sources)
            or [p for p in sources if p.startswith(TASKS + "/") and "/assets/" not in p] != task_files):
        raise ValueError("Native source mounts require a matching image-owned provider registration")
    for path in sources:
        parts = PurePosixPath(relative(path)).parts
        if parts[0] not in {"config", "contracts", "local_platform"} or any(
            part.startswith(".") or part == "__pycache__" for part in parts
        ):
            raise ValueError("Native provider source lies outside the registered source directories")
        if not ordinary(root, path).is_file():
            raise ValueError("Native provider sources must be ordinary files")
    module = "local_platform/generation/" + module_name
    file = ordinary(root, module + ".py", exists=False)
    package = ordinary(root, module, exists=False)
    if file.exists() == package.exists() or not (file.is_file() or ordinary(root, module + "/__init__.py").is_file()):
        raise ValueError("Native source provider must identify one installed module")


def _dedicated(root, key):
    drawer = key in DRAWERS
    name = "robocasa_mimicgen_drawers" if drawer else "robocasa_mimicgen"
    path = "config/generation/" + name.replace("_", "-") + ".json"
    registry = "config/generation/" + ("robocasa-registry-sources.json" if drawer else "robocasa-sources.json")
    _provider(root, name, name, [], {path, registry})
    binding = _read(root, path)
    records = _read(root, registry)
    schema = "robocasa-source-registry.v1" if drawer else "robocasa-official-sources.v1"
    rows = records.get("sources")
    if (records.get("schema_version") != schema or not isinstance(rows, list)
            or any(not isinstance(row, dict) for row in rows)):
        raise ValueError("Invalid official RoboCasa source registry")
    selected = [row for row in rows if row.get("id") == DEDICATED[key]]
    if len(selected) != 1:
        raise ValueError("Dedicated RoboCasa source must be registered exactly once")
    source = selected[0]
    if drawer:
        tasks = binding.get("tasks")
        if (binding.get("schema_version") != "robocasa-mimicgen-drawers-binding.v1"
                or not isinstance(tasks, dict) or set(tasks) != set(DRAWERS) or not isinstance(tasks[key], dict)):
            raise ValueError("Invalid dedicated RoboCasa drawer binding")
        task = tasks[key]
        if (task.get("recipe_id") != f"robocasa.{key}.mimicgen.v1"
                or task.get("source_archive_sha256") != source.get("sha256")
                or task.get("source_index_sha256") != source.get("source_index_sha256")
                or not _checksum(task.get("dataset_meta_sha256"))
                or task["dataset_meta_sha256"] != source.get("dataset_meta_sha256")
                or task.get("assets_manifest_sha256") != binding.get("assets_manifest_sha256")):
            raise ValueError("Drawer preparation differs from its registered source")
    else:
        if binding.get("schema_version") != "robocasa-mimicgen-binding.v1":
            raise ValueError("Invalid dedicated RoboCasa sink binding")
        task = binding
    if task.get("source_id") != DEDICATED[key]:
        raise ValueError("Dedicated RoboCasa preparation uses the wrong source")
    # Leave both original registry documents intact. The packager consumes a
    # source and a preparation, not a new official task declaration.
    return {"source": source}, task


def _door_stages(key, task):
    opening = key.startswith("Open")
    part = "handle" if opening else "door"
    signals = (f"stage_contact_{part}_1", "stage_open_door_1" if opening else "stage_close_door_1",
               f"stage_contact_{part}_2", None)
    rows = task.get("official_subtasks")
    if (not isinstance(rows, list) or len(rows) != 4 or task.get("official_config_class") != f"Kitchen{key}_Config"
            or task.get("template") != f"mimicgen/exps/templates/robocasa/single_stage/kitchen_doors/{key}.json"):
        return False
    for i, (row, signal) in enumerate(zip(rows, signals)):
        if not isinstance(row, dict) or row.get("stage") != f"stage_{i+1}":
            return False
        for view in ("raw", "effective"):
            item = row.get(view)
            if (not isinstance(item, dict) or item.get("object_ref") != f"{part}_{i//2+1}"
                    or "subtask_term_signal" not in item or item["subtask_term_signal"] != signal):
                return False
    return True


def _task(root, key):
    path = f"{TASKS}/{key}.json"
    data = _read(root, path)
    task = data.get("runtime")
    provider_id = _task_provider(key)
    dedicated = DOOR_PROVIDERS.get(key)
    if (data.get("schema_version") != "robocasa-mimicgen-task.v1" or data.get("task_id") != key
            or data.get("official_task_name") != key or "benchmark_id" in data or not isinstance(task, dict)
            or task.get("recipe_id") != f"robocasa.{key}.mimicgen.v1"
            or task.get("provider_id") != provider_id or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", provider_id)
            or not isinstance(data.get("source"), dict) or data["source"].get("bootstrap_manifest") != f"assets/{key}.json"
            or (dedicated and (dedicated[0] != provider_id or not _door_stages(key, task)))):
        raise ValueError("Invalid registered native mount configuration")
    _provider(root, provider_id, dedicated[1] if dedicated else "robocasa_mimicgen_tasks", [path],
              {f"{TASKS}/assets/{key}.json"})
    return data, task


def registration(root, key):
    definition, task = _dedicated(root, key) if key in DEDICATED else _task(root, key)
    source = definition.get("source")
    prepared = task.get("prepared")
    interface = "PnP" + key.removeprefix("PickPlace") if key.startswith("PickPlace") else key
    if (not isinstance(source, dict) or source.get("task_id") != key or source.get("benchmark_id") != "robocasa"
            or source.get("method") != "SOURCE_REPLAY" or source.get("robot_id") != "PandaOmron"
            or source.get("control_mode") != "HYBRID_MOBILE_BASE_OSC_POSE"
            or not _checksum(source.get("sha256")) or not _checksum(source.get("source_index_sha256"))
            or not all(_checksum(task.get(k)) for k in ("input_sha256", "input_provenance_sha256", "assets_manifest_sha256"))
            or not isinstance(prepared, dict) or not _checksum(prepared.get("sha256"))
            or prepared.get("source_input_sha256") != task["input_sha256"]
            or prepared.get("interface_type") != "robosuite" or prepared.get("interface_name") != "MG_" + interface
            or prepared.get("demo_keys") != [f"demo_{i}" for i in range(10)]):
        raise ValueError("Invalid registered native mount configuration")
    return definition, task


def verify_provenance(definition, task, provenance):
    """Bind the frozen first ten adapted demonstrations to this official registry entry."""
    source = definition["source"]
    identity = provenance.get("source_identity")
    episodes = provenance.get("selected_episodes")
    selection = provenance.get("selection")
    if (provenance.get("schema_version") != "robocasa-mimicgen-input.v1"
            or provenance.get("sha256") != task["input_sha256"]
            or provenance.get("original_published_hdf5") is not False
            or not isinstance(identity, dict) or identity.get("source") != source
            or not _checksum(identity.get("manifest_sha256"))
            or not isinstance(selection, dict) or selection.get("n") != 10 or selection.get("filter_key") is not None
            or not isinstance(episodes, list) or len(episodes) != 10 or any(not isinstance(row, dict) for row in episodes)
            or [row.get("hdf5_demo") for row in episodes] != task["prepared"]["demo_keys"]
            or [row.get("source_episode") for row in episodes] != [f"episode_{i:06d}" for i in range(10)]):
        raise ValueError("Prepared demonstrations differ from the registered native source")
    # The original sink adapter recorded the ID pair only in source_identity.source.
    for field, expected in (("source_id", source["id"]), ("task_id", source["task_id"])):
        if source["task_id"] == SINK and field not in provenance:
            continue
        if provenance.get(field) != expected:
            raise ValueError("Prepared demonstration task and source differ")
