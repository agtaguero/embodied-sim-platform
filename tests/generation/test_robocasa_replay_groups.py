"""Bounded offline export checks for mixed native replay layouts."""
import copy
import json
from types import SimpleNamespace
import zipfile

import numpy as np
import pytest

from local_platform.data_assets.dataset import publish_dataset, read_manifest, write_episode
from local_platform.generation.export_identity import code_identity
from scripts.validation import validate_robocasa_replay_groups as replay
from .test_generation_dataset import episode


def fixture(root, *, different_split=False, repeat_family=False, vary_profile=False):
    files, records = [], []
    for i, width in enumerate([7, 9, 7]):
        arrays, metadata = episode()
        arrays["sim_time_ns"] *= 5_000_000
        arrays["state__mujoco_flattened"] = np.arange(3 * width, dtype=np.float64).reshape(3, width)
        metadata["profile"].update(robot_id="PandaOmron", control_mode="test")
        if vary_profile and i == 2:
            metadata["profile"]["renderer"] = {"diagnostic": 1}
        metadata["quality"]["all_source_commands_executed"] = True
        candidate, family = f"item-{i}", f"source-{0 if repeat_family else i}"
        original = f"episode_{i:06d}"
        metadata.update(source_family_id=family, split="DEV" if i == 1 and different_split else "TRAIN")
        metadata["provenance"].update(provider="robocasa_registry_source_replay", source_episode=original,
                                      generation_spec_sha256="1" * 64, source_sha256="2" * 64)
        files.append(write_episode(root / "raw", candidate, arrays, metadata))
        records.append(dict(candidate_id=candidate, source_family_id=family, steps=2, source_episode=original,
                            initial_state_exact=True, final_native_success=True))
    execution = dict(lerobot_export_code_sha256=code_identity(),
                     official_source=dict(source=dict(sha256="2" * 64), manifest_sha256="3" * 64))
    parent = publish_dataset(root / "raw", root / "private", dict(
        id="source", task_id="unit-task", recipe_id="example", plan_sha256="1" * 64, purpose="DATASET",
        execution=execution, native_success_verified=True, status="READY", split="TRAIN",
        quality_origin="native_generation"), files)
    audit = dict(status="passed", schema_version="robocasa-registry-replay-audit.v1",
                 dataset_sha256=parent["sha256"], source_sha256="2"*64, source_manifest_sha256="3"*64,
                 full_source_execution=True, episodes=records, exact_original_commands=6)
    return root / "private/source", parent, audit


def fake_writer(dataset, archive, *, lease, max_wall_seconds, frozen_code_sha256):
    view = read_manifest(dataset)
    assert not view.get("native_success_verified") and view["quality_origin"] == "derived_subset"
    proof = dict(verified=True, export_code_sha256=frozen_code_sha256, dataset_sha256=view["sha256"],
                 action_conversion="none", episodes=len(view["episodes"]), frames=2 * len(view["episodes"]),
                 episode_provenance=[{"metadata": {"sha256": row["sha256"]}} for row in view["episodes"]])
    with zipfile.ZipFile(archive, "x") as stream:
        stream.write(dataset / "manifest.json", "provenance/native/manifest.json")
        stream.writestr("provenance/export.json", json.dumps(proof))
    return proof


def test_partitioned_views_have_exact_parent_coverage_and_no_new_qualification(tmp_path, monkeypatch):
    source, parent, audit = fixture(tmp_path)
    assert not parent["export_summary"]["lerobot_v3"]["supported"]
    monkeypatch.setattr(replay, "write_lerobot", fake_writer)
    lease, output = SimpleNamespace(assert_current=lambda: None), tmp_path / "out"
    result = replay.validate(source, audit, output, lease, 60)
    assert result["episodes"] == 3 and result["frames"] == 6 and not result["native_qualification"]
    assert result["dataset_sha256"] == parent["sha256"]
    members = [row["sha256"] for row in parent["episodes"]]
    assert [group["members"] for group in result["groups"]] == [members[::2], [members[1]]]
    for group in result["groups"]:
        with zipfile.ZipFile(output / group["file"]) as archive:
            view = json.loads(archive.read("provenance/native/manifest.json"))
            assert view["parent_dataset_sha256"] == parent["sha256"]
            assert view["parent_dataset_id"] == parent["id"]
            assert all(row in parent["episodes"] for row in view["episodes"])
    assert read_manifest(source) == parent
    with pytest.raises(FileExistsError):
        replay.validate(source, audit, output, lease, 60)
    with pytest.raises(ValueError, match="outside"):
        replay.validate(source, audit, source / "out", lease, 60)
    assert json.loads((output / "report.json").read_text()) == result


def test_matching_width_does_not_merge_different_profiles(tmp_path):
    source, parent, audit = fixture(tmp_path, vary_profile=True)
    assert len(replay.groups(source, parent, audit)) == 3


@pytest.mark.parametrize("reason", ["different_split", "repeat_family"])
def test_partitioning_cannot_hide_parent_split_or_duplicate_source(tmp_path, reason):
    source, parent, audit = fixture(tmp_path, **{reason: True})
    with pytest.raises(ValueError, match="episode"):
        replay.groups(source, parent, audit)


@pytest.mark.parametrize("edit", [
    lambda a: a.update(dataset_sha256="0"*64),
    lambda a: a.update(source_manifest_sha256="0"*64),
    lambda a: a.update(full_source_execution=False),
    lambda a: a.update(exact_original_commands=1),
    lambda a: a["episodes"].pop(),
    lambda a: a["episodes"][1].update(steps=1),
    lambda a: a["episodes"][1].update(initial_state_exact=False),
    lambda a: a["episodes"][1].update(final_native_success=False),
    lambda a: a["episodes"].reverse(),
])
def test_incomplete_or_mismatched_command_audit_is_rejected(tmp_path, edit):
    source, parent, audit = fixture(tmp_path)
    edit(audit)
    with pytest.raises(ValueError):
        replay.groups(source, parent, audit)


@pytest.mark.parametrize("fault", ["reader", "archive", "lease", "deadline"])
def test_no_completion_report_after_incomplete_official_verification(tmp_path, monkeypatch, fault):
    source, parent, audit = fixture(tmp_path)

    def writer(*args, **kwargs):
        proof = copy.deepcopy(fake_writer(*args, **kwargs))
        if fault == "archive":
            proof["frames"] += 1
        if fault == "reader":
            raise ValueError("reader unavailable")
        return proof

    def check():
        if fault == "lease":
            raise RuntimeError("capacity lost")

    monkeypatch.setattr(replay, "write_lerobot", writer)
    with pytest.raises((ValueError, RuntimeError, TimeoutError)):
        replay.validate(source, audit, tmp_path / "output", SimpleNamespace(assert_current=check),
                        0 if fault == "deadline" else 60)
    assert not (tmp_path / "output/report.json").exists()
    assert read_manifest(source) == parent
