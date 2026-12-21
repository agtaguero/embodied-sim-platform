"""Installation inventory tests use only names and links in a temporary tree."""

import json
from pathlib import Path

import pytest

from scripts.dev import review_runtime_consumers as review


def checkout(tmp_path):
    (tmp_path / ".sim-platform-root").touch()
    return tmp_path


def link(root, unit, interpreter):
    p = root / unit / "bin/python"
    p.parent.mkdir(parents=True)
    p.symlink_to(interpreter)
    return p


def report(root):
    return review.review(root, review.inventory.read(review.inventory.CATALOG),
                         review.inventory.read(review.inventory.CATALOG.with_name("workstation-release.json")))


def test_materials_match_local_consumer_mapping():
    catalog = review.inventory.read(review.inventory.CATALOG)
    for role, entry in catalog.items():
        if "materials" not in entry:
            continue
        inputs = review.inventory.read(review.inventory.ROOT / entry["materials"])
        for runtime in inputs["runtimes"]:
            assert role in review.ROLES["envs/" + runtime["name"]]


def test_independent_mujoco_and_default_share_an_interpreter_across_release_slots(tmp_path):
    root = checkout(tmp_path)
    python = root / ".runtimes/python/demo/bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    link(root, ".venv", python)
    link(root, ".runtimes/envs/capture-mujoco", python)
    state = review.inventory.read(review.inventory.CATALOG.with_name("workstation-release.json"))
    catalog = review.inventory.read(review.inventory.CATALOG)
    del state["current"]["images"]["worker-mujoco"]
    result = review.review(root, catalog, state)
    units = result["units"]
    assert "worker-mujoco" in result["slots"]["rollback"]
    assert units["envs/capture-mujoco"]["targets"] == ["worker-mujoco"]
    assert "worker-mujoco" in units[".venv"]["targets"]
    for unit in (".venv", "envs/capture-mujoco"):
        assert "worker-mujoco" in units[unit]["outside_current"]
    assert units["python/demo"]["linked_environments"] == [".venv", "envs/capture-mujoco"]
    assert not result["unclassified"] and not result["unresolved"]


def test_links_and_reference_slots_do_not_establish_retirement(tmp_path, monkeypatch):
    root = checkout(tmp_path)
    python = root / ".runtimes/python/demo/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("never execute this")
    (root / ".runtimes/python/alias").symlink_to("demo")
    (root / ".runtimes/python/.lock").touch()
    units = [".venv", ".runtimes/envs/maniskill", ".runtimes/envs/generation-robocasa",
             ".runtimes/envs/protobuf-build", ".runtimes/envs/unknown"]
    for unit in units:
        link(root, unit, python)
    original = Path.open

    def no_open(p, *args, **kwargs):
        assert not p.is_relative_to(root), "unexpected host payload read"
        return original(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_open)
    result = report(root)
    found = result["units"]
    assert len(result["slots"]["current"]) == 22 and "postgres" not in result["slots"]["current"]
    assert not result["unmapped_roles"]["current"] and not result["unresolved"]
    assert found["envs/maniskill"]["targets"] == ["bench-maniskill", "policy-maniskill-torch"]
    assert found["envs/generation-robocasa"]["outside_current"] == ["replay-robocasa"]
    assert found["envs/protobuf-build"]["other_uses"] and not found["envs/protobuf-build"]["targets"]
    assert result["unclassified"] == ["envs/unknown"]
    assert result["metadata"] == ["python/.lock"] and found["python/alias"]["alias_for"] == "python/demo"
    assert found["python/demo"]["linked_environments"] == sorted(u.removeprefix(".runtimes/") for u in units)
    assert "running processes" in result["not_checked"] and "rollback" in result["not_checked"]


def test_invalid_links_are_visible_without_disclosing_external_paths(tmp_path):
    root = checkout(tmp_path)
    outside = root / ".runtimes/sources/private-name"
    outside.parent.mkdir(parents=True)
    outside.touch()
    link(root, ".venv", outside)
    link(root, ".runtimes/envs/broken", "absent")
    link(root, ".runtimes/envs/recursive", "python")
    (root / ".runtimes/envs/alias").symlink_to(root / ".venv")
    result = report(root)
    assert result["unresolved"] == [".venv", "envs/alias", "envs/broken", "envs/recursive"]
    assert outside.name not in json.dumps(result)
    assert outside.is_file()


def test_a_clean_checkout_does_not_imply_that_the_site_is_ready(tmp_path, capsys):
    review.main(["--installation", str(checkout(tmp_path))])
    data = json.loads(capsys.readouterr().out)
    assert data["units"] == {".venv": {"kind": "absent", "targets": list(review.ROLES[".venv"]),
                                      "other_uses": review.OTHER_USES[".venv"], "outside_current": []}}
    assert "native acceptance" in data["not_checked"]
    assert not (tmp_path / ".runtimes").exists()


def test_refuse_invalid_root_related_links_and_invalid_inventory(tmp_path):
    with pytest.raises(ValueError, match="installation root"):
        report(tmp_path)
    root = checkout(tmp_path)
    folder = root / ".runtimes"
    folder.mkdir()
    (folder / "envs").symlink_to(tmp_path.parent)
    with pytest.raises(ValueError, match="Cannot enumerate"):
        report(root)
    with pytest.raises(ValueError, match="inventory"):
        review.review(root, {}, {})


def test_show_an_unmapped_project_image_only_in_the_slot_that_uses_it(tmp_path):
    root = checkout(tmp_path)
    catalog = review.inventory.read(review.inventory.CATALOG)
    state = review.inventory.read(review.inventory.CATALOG.with_name("workstation-release.json"))
    catalog["new-workload"] = catalog["worker-data"]
    rows = state["current"]["images"]
    rows["new-workload"] = rows.pop("worker-data")
    data = review.review(root, catalog, state)
    assert data["unmapped_roles"] == {"current": ["new-workload"], "rollback": []}
    assert data["units"][".venv"]["outside_current"] == ["worker-data"]
    assert "worker-data" in data["slots"]["rollback"]
