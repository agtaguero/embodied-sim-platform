"""Fixed CPU dataset import/download entry point, supervised by the Pod worker."""
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

from local_platform.data_assets.dataset import atomic_json, export_dataset, read_json


def transfer(request):
    operation = request.get("operation")
    if operation == "download":
        if set(request) != {"operation", "directory", "output"}:
            raise ValueError("Invalid dataset download contract")
        export_dataset(Path(request["directory"]), Path(request["output"]))
        return {"ok": True}
    if operation != "import" or set(request) != {"operation", "archive", "output", "import_id", "families", "aliases"}:
        raise ValueError("Invalid dataset import contract")
    from local_platform.generation.worker import constrain_import_memory
    from local_platform.generation_control.records import GenerationRecords
    from local_platform.generation_control.service import GenerationService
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
    manifest = service._import_archive(Path(request["archive"]), request["import_id"], lease)
    return {"ok": True, "manifest": manifest, "families": service._families(), "aliases": service._family_aliases()}


def main():
    if len(sys.argv) != 3:
        raise ValueError("Dataset transfer requires request and response files")
    if not os.environ.get("SIM_PLATFORM_MEMORY_MIB"):
        raise RuntimeError("Dataset transfer requires a declared Pod allocation")
    result = transfer(read_json(sys.argv[1]))
    atomic_json(sys.argv[2], result)


if __name__ == "__main__":
    main()
