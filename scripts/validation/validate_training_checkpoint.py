#!/usr/bin/env python3
"""Independently reload a downloaded state-BC checkpoint against its exact data ZIP."""
import argparse
import json
import os
from pathlib import Path
import tempfile

from local_platform.data_assets.dataset import atomic_json, file_digest
from local_platform.training.archive import extract, inventory
from local_platform.training.parameters import parameters


def verify(checkpoint, archive):
    with tempfile.TemporaryDirectory(prefix="sim-training-readback-") as work:
        root = Path(work)
        os.environ.update(HF_HOME=str(root / "cache"), HF_DATASETS_CACHE=str(root / "cache/datasets"),
                          HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1")
        import numpy as np
        import torch
        from torch import nn
        from local_platform.generation.lerobot_export import official_reader
        from local_platform.native.cpu_resources import assigned_cpu_threads
        torch.set_num_threads(assigned_cpu_threads())
        saved = torch.load(checkpoint, map_location="cpu", weights_only=True)
        if saved.get("schema") != "sim-platform-state-bc.v1":
            raise ValueError("Unsupported checkpoint schema")
        spec = parameters(saved["training"])
        fixed = saved["input_identity"]
        if file_digest(archive) != fixed["sha256"] or Path(archive).stat().st_size != fixed["size_bytes"]:
            raise ValueError("Export ZIP differs from the training input")
        source = inventory(archive)
        if (source["report"]["dataset_sha256"] != fixed["dataset_sha256"]
                or source["profile"] != saved["robot_control"]
                or saved["action_mapping"] != source["report"]["mapping"][spec["action_key"]]):
            raise ValueError("Dataset/robot/action contract differs from the checkpoint")
        data = root / "dataset"
        extract(archive, data)
        reader_class, _ = official_reader()
        reader = reader_class("local/" + spec["dataset_id"], root=data, download_videos=False)
        row = reader.hf_dataset.select_columns(spec["observation_keys"]).with_format("numpy")[0]
        x = torch.from_numpy(np.concatenate([np.asarray(row[key], dtype=np.float32).reshape(-1)
                                            for key in spec["observation_keys"]])).reshape(1, -1)
        if x.shape[1] != saved["input_dim"]:
            raise ValueError("Checkpoint observation dimensions differ")
        model = nn.Sequential(nn.Linear(saved["input_dim"], spec["hidden_dim"]), nn.Tanh(),
                              nn.Linear(spec["hidden_dim"], saved["output_dim"]))
        model.load_state_dict(saved["state_dict"])
        with torch.no_grad():
            prediction = model((x - saved["mean"]) / saved["scale"])
        if not torch.isfinite(prediction).all() or list(prediction.shape) != [1, saved["output_dim"]]:
            raise ValueError("Reloaded checkpoint forward failed")
        return {"schema": "sim-platform-training-download-readback.v1", "passed": True,
                "checkpoint_sha256": file_digest(checkpoint), "export_sha256": fixed["sha256"],
                "input_identity": fixed, "training": spec, "steps": saved["steps"],
                "shape": list(prediction.shape), "prediction": prediction.tolist()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--export", dest="archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.checkpoint, args.archive)
    atomic_json(args.output, result)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
