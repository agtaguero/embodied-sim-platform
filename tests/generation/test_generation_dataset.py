from pathlib import Path
import zipfile

import numpy as np
import pytest

from local_platform.data_assets.dataset import export_dataset, iter_transitions, load_arrays, publish_dataset, read_episode, read_manifest, source_fingerprint, unpack_dataset, validate_arrays, write_episode
from local_platform.native.content import safe_path


def episode():
    arrays = {"obs__rgb": np.arange(3 * 3 * 4 * 3, dtype=np.uint8).reshape(3, 3, 4, 3),
              "obs__qpos": np.zeros((3, 2), np.float32), "state__object": np.ones((3, 3), np.float32),
              "command__joint_position": np.full((2, 2), .2, np.float32), "rewards": np.array([0., 1.]),
              "terminated": np.array([False, True]), "truncated": np.array([False, False]),
              "sim_time_ns": np.array([0, 10, 20], np.int64)}
    metadata = {"task_id": "unit-task", "profile": {"command_fields": {"command__joint_position": {"units": "rad", "reference": "absolute"}},
                "control_frequency_hz": 20}, "provenance": {"native": True},
                "quality": {"accepted": True, "native_success": True}, "split": "TRAIN", "source_family_id": "family-original"}
    return arrays, metadata


def dataset(tmp_path, source=None):
    arrays, metadata = episode() if source is None else source
    relative = write_episode(tmp_path / "raw", "candidate-000000", arrays, metadata)
    manifest = publish_dataset(tmp_path / "raw", tmp_path / "datasets",
        {"id": "dataset-test", "generation_id": "gen-test", "created_at": "2026", "status": "READY", "task_id": "unit-task", "target_episodes": 1}, [relative])
    return tmp_path / "datasets" / manifest["id"]


def test_training_roundtrip_preserves_commands_observations_and_terminal(tmp_path):
    directory = dataset(tmp_path)
    transitions = list(iter_transitions(directory))
    assert len(transitions) == 2
    assert transitions[-1]["terminated"] is True
    assert set(transitions[0]["observation"]) == {"obs__rgb", "obs__qpos"}
    np.testing.assert_allclose(transitions[0]["command"]["command__joint_position"], [.2, .2])
    np.testing.assert_array_equal(transitions[0]["next_observation"]["obs__qpos"], [0, 0])
    with pytest.raises(ValueError, match="obs__"):
        list(iter_transitions(directory, observation_keys=["state__object"]))
    assert "success" not in transitions[0]


def test_maniskill_transition_success_survives_read_and_training_exports(tmp_path):
    import h5py
    from local_platform.generation.exports import write_hdf5
    from local_platform.generation.lerobot_export import feature_mapping, frame_values

    arrays, metadata = episode()
    metadata["profile"].update(benchmark_id="maniskill", robot_id="panda", control_mode="joint_position",
                               end_condition="complete official solver trajectory with final native success")
    arrays["success"] = np.array([True, False])
    arrays["terminated"] = np.array([True, False])
    arrays["truncated"] = np.array([True, True])
    directory = dataset(tmp_path, (arrays, metadata))
    assert [(row["success"], row["terminated"], row["truncated"]) for row in iter_transitions(directory)] == [
        (True, False, False), (False, False, True)]
    for request in ({"format": "native_hdf5"},
                    {"format": "robomimic_hdf5", "observation_keys": ["obs__qpos"],
                     "action_key": "command__joint_position", "action_low": [-1, -1], "action_high": [1, 1]}):
        path = write_hdf5(directory, tmp_path / (request["format"] + ".h5"), request)
        with h5py.File(path) as exported:
            flags = exported["data/demo_0/success"]
            assert flags.dtype == np.dtype(bool)
            np.testing.assert_array_equal(flags[:], arrays["success"])
            np.testing.assert_array_equal(exported["data/demo_0/terminated"][:], arrays["terminated"])
            if request["format"] == "robomimic_hdf5":
                np.testing.assert_array_equal(exported["data/demo_0/dones"][:], [False, True])
    features, mapping = feature_mapping(arrays)
    assert mapping["native.success"] == {"key": "success", "offset": 0, "source_dtype": "bool"}
    assert [frame_values(arrays, i, features, mapping)["native.success"].item() for i in range(2)] == [1, 0]


@pytest.mark.parametrize("flags", [np.array([1, 0], np.uint8), np.ones((2, 1), bool), np.ones(3, bool)])
def test_maniskill_success_requires_boolean_transitions(flags):
    arrays, metadata = episode()
    arrays["success"] = flags
    with pytest.raises(ValueError, match="Unknown episode array"):
        validate_arrays(arrays, profile=metadata["profile"])
    metadata["profile"].update(benchmark_id="maniskill", end_condition="complete official solver trajectory with final native success")
    with pytest.raises(ValueError, match="success"):
        validate_arrays(arrays, profile=metadata["profile"])


@pytest.mark.parametrize("field,value,reason", [
    ("obs__qpos", np.zeros((2, 2)), "T\\+1/T"),
    ("command__joint_position", np.zeros((3, 2)), "T\\+1/T"),
    ("sim_time_ns", np.array([0, 10, 10], np.int64), "increase"),
    ("sim_time_ns", np.array([0, np.iinfo(np.int64).max, np.iinfo(np.int64).min], np.int64), "increase"),
    ("sim_time_ns", np.array([0., 10., 20.]), "int64"),
    ("terminated", np.array([True, True]), "final"),
    ("rewards", np.array([0., np.nan]), "finite"),
    ("obs__qpos", np.array([[object()], [object()], [object()]], dtype=object), "pickle"),
])
def test_invalid_transition_contract_rejected(field, value, reason):
    arrays, _ = episode()
    arrays[field] = value
    with pytest.raises(ValueError, match=reason):
        validate_arrays(arrays)


def test_immutable_candidate_and_checksum(tmp_path):
    arrays, metadata = episode()
    path = write_episode(tmp_path, "candidate-000000", arrays, metadata)
    with pytest.raises(ValueError, match="already"):
        write_episode(tmp_path, "candidate-000000", arrays, metadata)
    binary = tmp_path / "episodes/candidate-000000.npz"
    binary.write_bytes(binary.read_bytes()[:-1] + b"!")
    with pytest.raises(ValueError, match="checksum"):
        read_episode(tmp_path, path)


def test_export_import_and_family_fingerprint_not_episode_id(tmp_path):
    directory = dataset(tmp_path)
    archive = export_dataset(directory, tmp_path / "export.zip")
    manifest = unpack_dataset(archive, tmp_path / "import")
    assert manifest["accepted_episodes"] == 1
    original, arrays = read_episode(directory, manifest["episodes"][0]["path"])
    assert source_fingerprint(original, arrays) == source_fingerprint(dict(original, candidate_id="renamed", source_family_id="fake"), arrays)
    assert len(list(iter_transitions(tmp_path / "import"))) == 2


@pytest.mark.parametrize("name", ["../outside", "/absolute", "a/../outside", "a\\outside", "./relative"])
def test_import_rejects_archive_traversal(tmp_path, name):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr(name, b"bad")
    with pytest.raises(ValueError):
        unpack_dataset(archive, tmp_path / "target")
    assert not (tmp_path / "target").exists()


def test_import_rejects_pickle_and_nested_decompression_budget(tmp_path):
    path = tmp_path / "objects.npz"
    np.savez(path, values=np.array([{}], dtype=object))
    with pytest.raises(ValueError, match="object"):
        load_arrays(path)
    path = tmp_path / "compressible.npz"
    np.savez_compressed(path, values=np.zeros((10000, 1000), np.uint8))
    with pytest.raises(ValueError, match="budget"):
        load_arrays(path, max_bytes=100000)


def test_failed_publication_never_leaves_ready_manifest(tmp_path):
    arrays, metadata = episode()
    path = write_episode(tmp_path / "raw", "candidate-000000", arrays, dict(metadata, quality={"accepted": True, "native_success": False}))
    with pytest.raises(ValueError, match="quality"):
        publish_dataset(tmp_path / "raw", tmp_path / "datasets", {"id": "dataset-test", "status": "READY"}, [path])
    assert not list((tmp_path / "datasets").iterdir())


def test_symlink_artifact_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "data"
    root.mkdir()
    (root / "episodes").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        safe_path(root, "episodes/one.json")


def test_publication_reads_back_copied_bytes_before_marking_ready(tmp_path, monkeypatch):
    from local_platform.data_assets import dataset as module
    arrays, metadata = episode()
    source = tmp_path / 'raw'
    relative = write_episode(source, 'candidate-000000', arrays, metadata)
    original_copy = module.shutil.copyfile
    def corrupt_copy(src, dst):
        result = original_copy(src, dst)
        if Path(dst).suffix == '.npz':
            target = Path(dst)
            payload = target.read_bytes()
            target.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
        return result
    monkeypatch.setattr(module.shutil, 'copyfile', corrupt_copy)
    with pytest.raises(ValueError, match='checksum'):
        publish_dataset(source, tmp_path/'datasets', {'id':'broken-copy', 'status':'READY'}, [relative])
    assert not list((tmp_path/'datasets').iterdir())
    read_episode(source, relative)  # Original is still readable and unchanged.


def test_idempotent_publication_does_not_accept_a_corrupted_existing_dataset(tmp_path):
    directory = dataset(tmp_path)
    manifest = read_manifest(directory)
    metadata, _ = read_episode(directory, manifest['episodes'][0]['path'])
    array = directory/metadata['array_file'];array.write_bytes(b'corrupted')
    with pytest.raises(ValueError, match='checksum'):
        publish_dataset(tmp_path/'raw', directory.parent, manifest, [entry['path'] for entry in manifest['episodes']])


def test_idempotent_publication_cannot_reuse_another_plan_identity(tmp_path):
    directory = dataset(tmp_path)
    manifest = read_manifest(directory)
    with pytest.raises(ValueError, match='different plan_sha256'):
        publish_dataset(tmp_path/'raw', directory.parent, {**manifest,'plan_sha256':'different'}, [entry['path'] for entry in manifest['episodes']])
