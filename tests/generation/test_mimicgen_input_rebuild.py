import h5py
import numpy as np
import pytest

from scripts.setup.prepare_mimicgen_task_inputs import compare_demonstrations, prepare


@pytest.fixture
def inputs(tmp_path):
    paths = [tmp_path / name for name in ("source.hdf5", "candidate.hdf5")]
    for path in paths:
        with h5py.File(path, "w") as out:
            for i in range(10):
                group = out.create_group(f"data/demo_{i}")
                group.attrs["model_file"] = "<mujoco/>"
                group.create_dataset("states", data=np.arange(6, dtype=np.float64).reshape(2, 3))
    return paths


@pytest.mark.parametrize("damage", ["array", "dtype", "metadata", "extra", "missing"])
def test_rebuild_rejects_changed_raw_payload(inputs, damage):
    with h5py.File(inputs[1], "a") as out:
        demo = out["data/demo_0"]
        if damage == "array":
            demo["states"][0, 0] = 1
        elif damage == "dtype":
            data = demo["states"][()].astype(np.float32)
            del demo["states"]
            demo.create_dataset("states", data=data)
        elif damage == "metadata":
            demo.attrs["model_file"] = "changed"
        elif damage == "extra":
            demo.create_group("datagen_info")
        else:
            del out["data/demo_9"]
    with pytest.raises(ValueError):
        compare_demonstrations(*inputs)


def test_official_annotations_are_the_only_allowed_addition(inputs):
    compare_demonstrations(*inputs)
    with h5py.File(inputs[1], "a") as out:
        for demo in out["data"].values():
            demo.create_group("datagen_info")
    compare_demonstrations(*inputs, prepared=True)
    with h5py.File(inputs[1], "a") as out:
        out["data/demo_0/states"][0, 0] = 9
    with pytest.raises(ValueError):
        compare_demonstrations(*inputs, prepared=True)


def test_prepare_never_overwrites_existing_or_official_source_directory(tmp_path):
    existing = tmp_path / ".local-data/generation-inputs/existing"
    existing.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        prepare(tmp_path, "OpenDrawer", existing)
    with pytest.raises(ValueError, match="new directory"):
        prepare(tmp_path, "OpenDrawer", tmp_path / ".local-data/source-replay/official")
    with pytest.raises(ValueError, match="new directory"):
        prepare(tmp_path, "OpenDrawer", tmp_path / ".local-data/generation-inputs/../source-replay/escaped")


@pytest.mark.parametrize("reviewed", [None, "b" * 64])
def test_stale_asset_binding_fails_before_writing_or_preparing(tmp_path, monkeypatch, reviewed):
    from local_platform import robocasa_assets
    from local_platform.generation.robocasa_mimicgen_drawers import runtime

    monkeypatch.setattr(runtime, "task_binding", lambda task: (
        {"sources": {}, "assets_manifest_sha256": "a" * 64}, {}))

    def reject(root, *, expected_manifest_sha256, fresh):
        assert root == tmp_path and fresh is True
        assert expected_manifest_sha256 == (reviewed or "a" * 64)
        raise ValueError("asset mismatch")

    monkeypatch.setattr(robocasa_assets, "identity", reject)
    output = tmp_path / ".local-data/generation-inputs/new"
    with pytest.raises(ValueError, match="asset mismatch"):
        prepare(tmp_path, "OpenDrawer", output, asset_manifest_sha256=reviewed)
    assert not output.exists()
