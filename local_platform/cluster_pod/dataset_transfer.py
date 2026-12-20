"""Fixed CPU dataset import/download entry point, supervised by the Pod worker."""
import os
import base64
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

from local_platform.data_assets.dataset import atomic_json, export_dataset, file_digest, read_json


def transfer(request):
    operation = request.get("operation")
    if operation == "download":
        if set(request) != {"operation", "directory", "output"}:
            raise ValueError("Invalid dataset download contract")
        export_dataset(Path(request["directory"]), Path(request["output"]))
        return {"ok": True}
    required = {"operation", "archive", "output", "import_id", "families", "aliases"}
    if operation == "import_inspected":
        required.add("inspection_sha256")
        if "logical_import_id" in request:
            required.add("logical_import_id")
    if (operation not in {"import", "import_inspected"} or set(request) - {"initial_preview"} != required
            or type(request.get("initial_preview", False)) is not bool):
        raise ValueError("Invalid dataset import contract")
    from local_platform.generation.worker import constrain_import_memory
    from local_platform.generation_control.records import GenerationRecords
    from local_platform.generation_control.service import GenerationService
    import_id = GenerationService.inspected_import_source(request) if operation == "import_inspected" else request["import_id"]
    constrain_import_memory()
    root = Path(request["output"])
    root.mkdir()
    service = GenerationService.__new__(GenerationService)
    service.root, service.datasets = root / "lineage", root / "datasets"
    service.records = GenerationRecords(service.root)
    service.root.mkdir()
    service.lock, service.dataset_assets = threading.RLock(), None
    service._link_dataset = lambda _manifest: {}
    atomic_json(service.root / "source-families.json", request["families"])
    atomic_json(service.root / "source-family-aliases.json", request["aliases"])
    lease = SimpleNamespace(child_environment=lambda environment: dict(environment),
                            pass_fds=(), assert_current=lambda: None)
    manifest = service._import_archive(Path(request["archive"]), import_id, lease)
    result = {"ok": True, "manifest": manifest, "families": service._families(), "aliases": service._family_aliases()}
    if operation == "import_inspected":
        from local_platform.data_assets.dataset_inspection import run

        inspection = run({"directory": service.datasets / manifest["id"], "dataset_id": manifest["id"],
                          "manifest_sha256": manifest["sha256"], "implementation_sha256": request["inspection_sha256"]})
        report = root / "inspection.json"
        atomic_json(report, {"ok": True, "result": inspection})
        result["inspection_sha256"] = file_digest(report)
    if request.get("initial_preview"):
        result["initial_preview"] = initial_preview(service.datasets / manifest["id"], manifest)
    return result


def initial_preview(directory, manifest):
    """Seal the first short RGB episode with its import, within a fixed byte budget."""
    from local_platform.data_assets.episode_preview import RecordedEpisode, MAX_SEGMENT_FRAMES
    from local_platform.native.content import safe_path

    entry = manifest["episodes"][0]
    index = read_json(safe_path(directory, entry["path"]))
    if index["T"] + 1 > MAX_SEGMENT_FRAMES or index["uncompressed_bytes"] > 2 * 1024**2:
        return None
    reader = RecordedEpisode(SimpleNamespace(dataset_directory=lambda _: directory, dataset=lambda _: manifest))
    episode = entry["candidate_id"]
    info = reader.details(manifest["id"], episode)
    images = info["image_keys"]
    if not images:
        return None
    field = images[0]
    frames, total = [], 0
    for number in range(info["frames"]):
        raw = reader.frame(manifest["id"], episode, number, field)
        total += len(raw)
        if total > 32 * 1024:
            return None
        frames.append(base64.b64encode(raw).decode("ascii"))
    return {"dataset_sha256": manifest["sha256"], "episode_id": episode,
            "index_sha256": index["sha256"], "array_sha256": index["array_sha256"],
            "field": field, "image_keys": images, "frames": frames}


def main():
    if len(sys.argv) != 3:
        raise ValueError("Dataset transfer requires request and response files")
    if not os.environ.get("SIM_PLATFORM_MEMORY_MIB"):
        raise RuntimeError("Dataset transfer requires a declared Pod allocation")
    result = transfer(read_json(sys.argv[1]))
    atomic_json(sys.argv[2], result)


if __name__ == "__main__":
    main()
