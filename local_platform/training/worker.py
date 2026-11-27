"""Real CPU behavioral-cloning updates, using the locked official LeRobot reader."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from local_platform.data_assets.dataset import atomic_json, file_digest, read_json
from local_platform.native.cpu_resources import assigned_cpu_threads
from .archive import MAX_OBSERVATION_WIDTH, extract, inventory
from .parameters import parameters


@contextmanager
def _training_scratch(archive, output):
    # Kubernetes mounts the attempt's ephemeral scratch at /tmp separately
    # from the output volume. A killed child cannot clean up, so neither the
    # unpacked input nor reader caches may be under the sealed attempt root.
    with TemporaryDirectory(prefix="sim-training-") as directory:
        scratch = Path(directory)
        if scratch.resolve().is_relative_to(output.parent.resolve()):
            raise ValueError("Training scratch must be outside the attempt output directory")
        unpacked, cache = scratch / "dataset", scratch / "reader-cache"
        environment = {"HF_HOME": str(cache), "HF_DATASETS_CACHE": str(cache / "datasets"),
                       "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1"}
        previous = {key: os.environ.get(key) for key in environment}
        try:
            extract(archive, unpacked)
            os.environ.update(environment)
            yield unpacked
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def train(request):
    if set(request) != {"archive", "output", "training", "input_identity"}:
        raise ValueError("Invalid fixed training invocation")
    training = parameters(request["training"])
    spec = SimpleNamespace(**training)
    archive, output = Path(request["archive"]), Path(request["output"])
    fixed = request["input_identity"]
    if fixed.get("dataset_id") != spec.dataset_id or fixed.get("export_id") != spec.export_id:
        raise ValueError("Training parameters differ from their frozen dataset/export identity")
    if file_digest(archive) != fixed["sha256"] or archive.stat().st_size != fixed["size_bytes"]:
        raise ValueError("Training export differs from its frozen bytes")
    source = inventory(archive)
    if source["report"]["dataset_sha256"] != fixed["dataset_sha256"]:
        raise ValueError("Training dataset differs from its frozen version")
    if (not set(spec.observation_keys) <= set(source["observation_keys"])
            or spec.action_key not in source["action_keys"]):
        raise ValueError("Selected fields are not numeric policy observations/actions")
    output.mkdir()
    with _training_scratch(archive, output) as unpacked:
        from local_platform.generation.lerobot_export import official_reader
        import numpy as np
        import torch
        from torch import nn
        torch.set_num_threads(assigned_cpu_threads())
        torch.manual_seed(spec.seed)
        reader_class, _ = official_reader()
        reader = reader_class("local/" + spec.dataset_id, root=unpacked, download_videos=False)
        if len(reader) != source["report"]["frames"] or reader.num_episodes != source["report"]["episodes"]:
            raise ValueError("Official reader frame/episode counts differ from frozen provenance")
        columns = [*spec.observation_keys, spec.action_key]
        rows = reader.hf_dataset.select_columns(columns).with_format("numpy")[:]
        def matrix(key):
            values = np.asarray(rows[key], dtype=np.float32).reshape(len(reader), -1)
            expected = source["report"]["features"][key]["shape"][0]
            if values.shape[1] != expected or not np.isfinite(values).all():
                raise ValueError("Training feature shape or finite-value contract failed: " + key)
            return torch.from_numpy(values.copy())
        x = torch.cat([matrix(key) for key in spec.observation_keys], dim=1)
        y = matrix(spec.action_key)
        if x.shape[1] > MAX_OBSERVATION_WIDTH:
            raise ValueError("Selected observations exceed the 512-dimensional minimal trainer budget")
        mean, scale = x.mean(0), x.std(0, unbiased=False).clamp_min(1e-6)
        normalized = (x - mean) / scale
        model = nn.Sequential(nn.Linear(x.shape[1], spec.hidden_dim), nn.Tanh(), nn.Linear(spec.hidden_dim, y.shape[1]))
        before = {key: value.detach().clone() for key, value in model.state_dict().items()}
        optimizer = torch.optim.Adam(model.parameters(), lr=spec.learning_rate)
        losses = []
        for step in range(1, spec.steps + 1):
            indices = torch.randint(len(x), (min(spec.batch_size, len(x)),))
            optimizer.zero_grad(set_to_none=True)
            loss = torch.nn.functional.mse_loss(model(normalized[indices]), y[indices])
            if not torch.isfinite(loss):
                raise ValueError("Training produced a nonfinite loss")
            loss.backward()
            optimizer.step()
            item = {"step": step, "loss": float(loss.detach())}
            losses.append(item)
            print(json.dumps(item), flush=True)
        changed = any(not torch.equal(before[key], value) for key, value in model.state_dict().items())
        if not changed or any(not torch.isfinite(value).all() for value in model.state_dict().values()):
            raise ValueError("Optimization did not produce finite updated parameters")
        checkpoint = {"schema": "sim-platform-state-bc.v1", "state_dict": model.state_dict(),
                      "mean": mean, "scale": scale, "input_dim": x.shape[1], "output_dim": y.shape[1],
                      "training": training, "input_identity": fixed, "robot_control": source["profile"],
                      "action_mapping": source["report"]["mapping"][spec.action_key], "steps": spec.steps,
                      "scope": "numeric-observation behavioral cloning; no visual policy or task-success claim"}
        checkpoint_path = output / "checkpoint.pt"
        torch.save(checkpoint, checkpoint_path)
        loaded = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
        restored = nn.Sequential(nn.Linear(loaded["input_dim"], spec.hidden_dim), nn.Tanh(),
                                 nn.Linear(spec.hidden_dim, loaded["output_dim"]))
        restored.load_state_dict(loaded["state_dict"])
        with torch.no_grad():
            prediction = restored((x[:1] - loaded["mean"]) / loaded["scale"])
            torch.testing.assert_close(prediction, model(normalized[:1]), rtol=0, atol=0)
        if not torch.isfinite(prediction).all():
            raise ValueError("Reloaded checkpoint forward is nonfinite")
        report = {"schema": "sim-platform-training-result.v1", "trainer": "state-bc-mlp", "device": "cpu",
                  "training": training, "input_identity": fixed, "robot_control": source["profile"],
                  "episodes": reader.num_episodes, "frames": len(reader), "steps": spec.steps, "losses": losses,
                  "parameters_updated": changed, "checkpoint_sha256": file_digest(checkpoint_path),
                  "reload_forward": {"passed": True, "shape": list(prediction.shape), "prediction": prediction.tolist()},
                  "scope": checkpoint["scope"], "cpu_threads": assigned_cpu_threads()}
        atomic_json(output / "report.json", report)
        print(json.dumps({"completed_steps": spec.steps, "checkpoint_sha256": report["checkpoint_sha256"],
                          "reload_forward_passed": True}), flush=True)
        return {"ok": True, "report": report}


def main():
    if len(sys.argv) != 3:
        raise ValueError("Training requires request and response files")
    atomic_json(sys.argv[2], train(read_json(sys.argv[1])))


if __name__ == "__main__":
    main()
