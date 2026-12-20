"""Synthetic worker-data smoke test. Run with python -B - from the image's /app.

Only the CPU handler contract is exercised here. The separate control-plane
tests supply a versioned object client and a cold API directory.
"""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
from PIL import Image

import local_platform
from local_platform.cluster_execution.artifacts import LocalizedInputs, ordinary, resolve_references, seal_outputs
from local_platform.cluster_execution.runner import stage_tree
from local_platform.cluster_pod.handlers import run_handler
from local_platform.data_assets.dataset import export_dataset, iter_episodes, publish_dataset, unpack_dataset, write_episode
from local_platform.data_assets.dataset_inspection import code_identity
from local_platform.native.content import file_digest


def sample_dataset(root, colors=(120, 210)):
    paths = []
    for number, green in enumerate(colors):
        rgb = np.zeros((3, 8, 8, 3), np.uint8)
        rgb[1, :, :, 1] = green
        arrays = {"obs__rgb": rgb, "obs__qpos": np.zeros((3, 2), np.float32),
                  "command__joint_position": np.ones((2, 2), np.float32), "rewards": np.ones(2, np.float32),
                  "terminated": np.array([False, True]), "truncated": np.zeros(2, bool),
                  "sim_time_ns": np.array([0, 100, 200], np.int64)}
        # Source ZIP claims success. Import must never turn this claim into native proof.
        metadata = {"task_id": "push", "profile": {"control_hz": 20}, "provenance": {"backend_id": "synthetic"},
                    "quality": {"accepted": True, "native_success": True},
                    "source_family_id": f"family-{number}", "split": "TRAIN"}
        paths.append(write_episode(root / "source", f"candidate-{number:06d}", arrays, metadata))
    publish_dataset(root / "source", root / "datasets", {"id": "dataset", "status": "READY", "task_id": "push"}, paths)
    return root / "datasets/dataset"


def worker(root, handler, invocation, inputs):
    """Supply localized synthetic inputs to the image's actual dispatch table."""
    incoming, output = root / "inputs", root / "output"
    incoming.mkdir(parents=True)
    output.mkdir()
    for name, data in inputs.items():
        path = ordinary(incoming, name, exists=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.read_bytes())
    localized = LocalizedInputs(incoming, {"files": [{"path": name} for name in inputs]})
    runtime = Path(local_platform.__file__).resolve().parents[1]
    request = resolve_references(invocation, localized, output, runtime)
    env = {"SIM_PLATFORM_MEMORY_MIB": "2048", "SIM_PLATFORM_DATA": str(root / "state"),
           "HOME": str(root), "TMPDIR": str(root), "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
    context = SimpleNamespace(output=output, runtime_root=runtime, log_bytes=1024**2, check=lambda: None, environment=env)
    result = run_handler(handler, request, context)
    assert result["status"] == "succeeded" and result["cleanup_complete"]
    return output, result, seal_outputs(output, {}, max_bytes=1024**2)


def import_archive(root, invocation):
    archive = root / "upload.zip"
    export_dataset(sample_dataset(root), archive)
    attempt = worker(root / "import", "dataset.import_inspected", invocation, {"archive.zip": archive})
    output, result, _ = attempt
    value = result["value"]
    report = output / "data/inspection.json"
    assert file_digest(report) == value["inspection_sha256"]
    inspection = json.loads(report.read_bytes())["result"]
    assert inspection["implementation_sha256"] == code_identity()
    assert inspection["manifest"] == value["manifest"]
    assert value["manifest"]["source_archive_sha256"] == file_digest(archive)
    assert value["manifest"]["native_success_verified"] is False
    assert value["initial_preview"]["episode_id"] == "candidate-000000"
    return attempt


def check_download(archive, directory, manifest):
    assert unpack_dataset(archive, directory) == manifest
    episodes = list(iter_episodes(directory))
    assert len(episodes) == 2
    for (metadata, arrays), green in zip(episodes, (120, 210), strict=True):
        assert metadata["provenance"]["import_origin_sha256"] == manifest["source_archive_sha256"]
        assert np.all(arrays["obs__rgb"][1, :, :, 1] == green)


def check_frame(raw, green):
    with Image.open(io.BytesIO(raw)) as image:
        assert image.size == (8, 8) and np.all(np.asarray(image)[:, :, 1] == green)


def smoke(root):
    request = {"operation": "import_inspected", "archive": {"$input": "archive.zip"}, "output": {"$output": "data"},
               "import_id": "import-smoke", "families": {}, "aliases": {}, "initial_preview": True,
               "inspection_sha256": code_identity()}
    output, result, _ = import_archive(root, {"request": request, "result_path": {"$output": "result.json"}})
    manifest = result["value"]["manifest"]
    inputs = stage_tree(output / "data/datasets" / manifest["id"], "dataset")
    frame = {"operation": "frames", "directory": {"$input": "dataset"}, "dataset_id": manifest["id"],
             "episode_id": "candidate-000001", "field": "obs__rgb", "index": 1, "count": 1}
    preview, _, _ = worker(root / "preview", "dataset.preview", frame, inputs)
    check_frame((preview / "frame-1.png").read_bytes(), 210)
    download = {"operation": "download", "directory": {"$input": "dataset"}, "output": {"$output": "dataset.zip"}}
    folder, _, _ = worker(root / "download", "cli.dataset_transfer",
                          {"request": download, "result_path": {"$output": "result.json"}}, inputs)
    check_download(folder / "dataset.zip", root / "reopened", manifest)
    return {"scope": "synthetic-cpu-handlers", "episodes": manifest["accepted_episodes"],
            "preview_episode": frame["episode_id"], "inspection_sha256": result["value"]["inspection_sha256"],
            "download_sha256": file_digest(folder / "dataset.zip")}


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run this test with Python assertions enabled")
    with TemporaryDirectory(prefix="cpu-data-") as scratch:
        print(json.dumps(smoke(Path(scratch))))
