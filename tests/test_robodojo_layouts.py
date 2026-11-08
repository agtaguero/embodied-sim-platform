from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from local_platform.robodojo.contracts import SPEC, sealed
from local_platform.robodojo.layouts import freeze_layout_inventory, select_candidate, verify_layout_inventory


def layout_files(tmp_path, suffixes=(0, 10, 2)):
    assets = tmp_path / "Assets"
    directory = assets / "Eval_Layout/RoboDojo/arx_x5/0"
    directory.mkdir(parents=True)
    expected = {}
    for suffix in suffixes:
        path = directory / f"stack_bowls_{suffix}.json"
        content = json.dumps({"Rigid": {"bowl": [{"category_idx": int(suffix)}]}}).encode()
        path.write_bytes(content)
        expected["Assets/" + path.relative_to(assets).as_posix()] = {
            "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
            "git_blob_sha1": hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()}
    return assets, expected


def test_inventory_uses_native_numeric_order_and_is_relocation_independent(tmp_path):
    assets, expected = layout_files(tmp_path)
    inventory = freeze_layout_inventory(assets, "stack_bowls", 0, expected_files=expected)
    assert [r["filename_suffix"] for r in inventory["candidates"]] == [0, 2, 10]
    assert select_candidate(inventory, 1)["relative_path"].endswith("_2.json")
    assert inventory["native_validity"] == "unverified_until_native_attempt"
    moved = tmp_path / "relocated"
    assets.rename(moved)
    verify_layout_inventory(inventory, moved)


def test_unverified_local_inventory_cannot_execute(tmp_path):
    assets, _ = layout_files(tmp_path)
    inventory = freeze_layout_inventory(assets, "stack_bowls", 0)
    verify_layout_inventory(inventory, assets, require_remote=False)
    with pytest.raises(ValueError, match="verified remote"):
        verify_layout_inventory(inventory, assets)


@pytest.mark.parametrize("mutation", ["missing", "changed", "extra", "symlink"])
def test_remote_queue_rejects_incomplete_or_changed_local_files(tmp_path, mutation):
    assets, expected = layout_files(tmp_path)
    directory = assets / "Eval_Layout/RoboDojo/arx_x5/0"
    path = directory / "stack_bowls_0.json"
    if mutation == "missing":
        path.unlink()
    elif mutation == "changed":
        path.write_text('{"changed":true}')
    elif mutation == "extra":
        (directory / "stack_bowls_3.json").write_text('{"extra":true}')
    else:
        content = path.read_bytes()
        path.unlink()
        outside = tmp_path / "outside.json"
        outside.write_bytes(content)
        path.symlink_to(outside)
    with pytest.raises(ValueError):
        freeze_layout_inventory(assets, "stack_bowls", 0, expected_files=expected)


def test_duplicate_suffix_and_noncanonical_names(tmp_path):
    assets, expected = layout_files(tmp_path, (0, "00"))
    with pytest.raises(ValueError, match="ambiguous"):
        freeze_layout_inventory(assets, "stack_bowls", 0, expected_files=expected)
    (assets / "Eval_Layout/RoboDojo/arx_x5/0/stack_bowls_00.json").unlink()
    (assets / "Eval_Layout/RoboDojo/arx_x5/0/not_stack_bowls_2.json").write_text("{}")
    inventory = freeze_layout_inventory(assets, "stack_bowls", 0)
    assert len(inventory["candidates"]) == 1


def test_inventory_seal_and_reconstructed_semantics_are_checked(tmp_path):
    assets, expected = layout_files(tmp_path)
    inventory = freeze_layout_inventory(assets, "stack_bowls", 0, expected_files=expected)
    changed = deepcopy(inventory)
    changed["candidates"][0]["layout_id"] = 4
    with pytest.raises(ValueError, match="digest"):
        verify_layout_inventory(changed, assets)
    changed.pop("sha256")
    with pytest.raises(ValueError, match="differs"):
        verify_layout_inventory(sealed(changed), assets)


def test_hf_lfs_pointer_git_blob_is_not_compared_with_hydrated_layout(tmp_path):
    assets, expected = layout_files(tmp_path)
    for entry in expected.values():
        entry["lfs_sha256"] = entry["sha256"]
        entry["git_blob_sha1"] = "f" * 40  # Remote Git tree identifies the LFS pointer.
    inventory = freeze_layout_inventory(assets, "stack_bowls", 0, expected_files=expected)
    verify_layout_inventory(inventory, assets)
    assert all(row["content_git_blob_sha1"] != "f" * 40 for row in inventory["candidates"])
    next(iter(expected.values()))["lfs_sha256"] = "e" * 64
    with pytest.raises(ValueError, match="bytes differ"):
        freeze_layout_inventory(assets, "stack_bowls", 0, expected_files=expected)


def test_native_task_catalog_preserves_full_scope_and_limits():
    catalog = json.loads((SPEC / "tasks.json").read_text())
    rows = catalog["tasks"]
    assert len(rows) == 54
    assert len({row["task_id"] for row in rows}) == 42
    assert sum(row["episodes_per_seed"] * len(row["eval_seeds"]) for row in rows) == 6300
    assert {row["native_step_limit"] for row in rows if row["task_id"] == "stack_bowls"} == {800}
    assert all(row["eval_seeds"] == [0, 1, 2] for row in rows)
