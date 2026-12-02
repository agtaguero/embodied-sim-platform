"""Read-only Pod mount paths declared by the image's registered native task."""
import json
from pathlib import Path, PurePosixPath
import re

from local_platform.robocasa_assets import MANIFEST, TREES
from ..artifacts import ordinary, relative
from . import libero_inputs, robodojo_inputs, robotwin_inputs, simpler_inputs

ARCHIVE = "runtime-data.zip"
ROBOCASA_EVALUATION = "robocasa-native/pretrain-v4"
PREFIX = "robocasa-mimicgen/"
ROOT = Path(__file__).resolve().parents[3]
TASKS = "config/generation/robocasa-mimicgen-tasks"


def task_id(name):
    if not isinstance(name, str) or not name.startswith(PREFIX):
        raise ValueError("Unknown registered native source layout")
    identifier = name[len(PREFIX):]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]+", identifier):
        raise ValueError("Invalid configured MimicGen task")
    return identifier


def mount_paths(definition, task):
    if definition.get("benchmark_id") == "robodojo":
        return {"assets": robodojo_inputs.MOUNT}
    if definition.get("benchmark_id") == "simpler":
        return dict(simpler_inputs.MOUNTS)
    if definition.get("benchmark_id") == "robotwin":
        return dict(robotwin_inputs.INVENTORIES[task["layout"]][0])
    if definition.get("benchmark_id") == "libero":
        return libero_inputs.mounts(definition)
    if definition.get("id") == "robocasa-pretrain-default.v4" and definition.get("benchmark_id") == "robocasa":
        return {"inventory": str(PurePosixPath(MANIFEST).parent), **TREES}
    source_id = definition["source"]["id"]
    if not isinstance(source_id, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", source_id):
        raise ValueError("Invalid registered native source ID")
    prepared_root = PurePosixPath(relative(task["input_provenance"])).parent.parent
    if (prepared_root.parent != PurePosixPath(".local-data/generation-inputs/robocasa-mimicgen-tasks") / source_id
            or str(prepared_root / "input/provenance.json") != task["input_provenance"]
            or str(prepared_root / "prepared.hdf5") != task["prepared"]["path"]):
        raise ValueError("Configured native preparation does not have its registered layout")
    return {"demonstrations": ".local-data/source-replay/" + source_id,
            "prepared": str(prepared_root), "inventory": str(PurePosixPath(MANIFEST).parent), **TREES}


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field in native source registration")
        result[key] = value
    return result


def registration(name):
    """Read the data declaration without importing a simulator or an executable provider."""
    if name == ROBOCASA_EVALUATION:
        protocol = json.loads(ordinary(ROOT, "config/evaluation-protocols/robocasa-pretrain-default.v4.json").read_bytes())
        assets = json.loads(ordinary(ROOT, "config/runtime-specs/robocasa/assets.json").read_bytes())
        source = json.loads(ordinary(ROOT, "config/runtime-specs/robocasa/source.json").read_bytes())
        if (protocol["id"] != "robocasa-pretrain-default.v4" or protocol["benchmark_id"] != "robocasa"
                or [row["revision"] for row in protocol["sources"] if row["id"] == "robocasa"] != [source["revision"]]
                or assets["manifest"] != MANIFEST or assets["schema"] != "robocasa-installed-assets-binding.v1"):
            raise ValueError("RoboCasa evaluation source differs from its registered protocol")
        return protocol, {"assets_manifest_sha256": assets["manifest_sha256"]}
    if isinstance(name, str) and name.startswith(robodojo_inputs.PREFIX):
        return robodojo_inputs.registration(ROOT, name)
    if name == simpler_inputs.LAYOUT:
        return simpler_inputs.registration(ROOT)
    if isinstance(name, str) and name in robotwin_inputs.INVENTORIES:
        return robotwin_inputs.registration(ROOT, name)
    if isinstance(name, str) and (name == libero_inputs.EVALUATION_LAYOUT or name.startswith(libero_inputs.PREFIX)):
        return libero_inputs.registration(ROOT, name)
    identifier = task_id(name)
    task_path = f"{TASKS}/{identifier}.json"
    data = json.loads(ordinary(ROOT, task_path).read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or not isinstance(data.get("runtime"), dict):
        raise ValueError("Invalid registered native mount configuration")
    task = data["runtime"]
    provider_id = task.get("provider_id")
    if (data.get("schema_version") != "robocasa-mimicgen-task.v1" or data.get("task_id") != identifier
            or data.get("official_task_name") != identifier or task.get("recipe_id") != f"robocasa.{identifier}.mimicgen.v1"
            or not isinstance(provider_id, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", provider_id)):
        raise ValueError("Invalid registered native mount configuration")
    provider_file = ordinary(ROOT, f"local_platform/generation/providers/{provider_id}.json")
    provider = json.loads(provider_file.read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(provider, dict):
        raise ValueError("Invalid registered native provider declaration")
    sources = provider.get("sources")
    required = {"schema_version", "id", "module", "sources", "resource_mode"}
    if (not required <= provider.keys() <= required | {"catalog"}
            or provider["schema_version"] != "generation-provider.v1" or provider["id"] != provider_id
            or provider["module"] != "robocasa_mimicgen_tasks" or provider["resource_mode"] not in {"gpu", "cpu_shared"}
            or not isinstance(provider.get("catalog", {}), dict) or not isinstance(sources, list) or len(sources) > 64
            or any(not isinstance(p, str) or len(p) > 240 for p in sources) or len(sources) != len(set(sources))
            or [p for p in sources if p.startswith(TASKS + "/") and "/assets/" not in p] != [task_path]):
        raise ValueError("Native source mounts require a matching image-owned provider registration")
    for path in sources:
        parts = PurePosixPath(relative(path)).parts
        if parts[0] not in {"config", "contracts", "local_platform"} or any(
            part.startswith(".") or part == "__pycache__" for part in parts
        ):
            raise ValueError("Native provider source lies outside the registered source directories")
        ordinary(ROOT, path)
    module = "local_platform/generation/robocasa_mimicgen_tasks"
    file = ordinary(ROOT, module + ".py", exists=False)
    package = ordinary(ROOT, module, exists=False)
    if file.exists() == package.exists() or not (file.is_file() or ordinary(ROOT, module + "/__init__.py").is_file()):
        raise ValueError("Native source provider must identify one installed module")
    return data, task


def layout(name):
    return mount_paths(*registration(name))
