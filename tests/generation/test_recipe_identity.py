"""Admission fingerprints bind execution conditions, not the checkout location.

Frozen plans keep absolute execution paths and still compare them exactly; only the
admission identity replaces the runtime root. No native runtime is required.
"""
import os

import pytest

from local_platform.generation import catalog
from scripts.validation import audit_robotwin_semantic_roles as audit

RECIPE = {"id": "fixture.recipe.v1", "provider": "fixture", "task_id": "task"}


def execution(root, *, env="generation", code="a" * 64):
    return {"runtime_root": str(root), "python": f"{root}/.runtimes/envs/{env}/bin/python",
            "source_path": f"{root}/.runtimes/sources/fixture-source", "cache_root": f"{root}/.cache",
            "code_sha256": code, "assets": [f"{root}/.runtimes/assets/a.bin", "/opt/vendor/b.bin"],
            "files": {f"{root}/.local-data/source-replay/x.h5": "b" * 64}}


def test_moving_the_runtime_root_keeps_the_admission_identity(tmp_path):
    first, second = tmp_path / "checkout-a", tmp_path / "mnt/checkout-b"
    assert catalog.recipe_identity(RECIPE, execution(first)) == catalog.recipe_identity(RECIPE, execution(second))
    assert execution(first) != execution(second)  # Plans still freeze the real paths.


@pytest.mark.parametrize("changed", [{"env": "other"}, {"code": "c" * 64}])
def test_relative_layout_and_content_still_change_the_identity(tmp_path, changed):
    assert (catalog.recipe_identity(RECIPE, execution(tmp_path))
            != catalog.recipe_identity(RECIPE, execution(tmp_path, **changed)))


def test_paths_outside_the_root_and_sibling_prefixes_stay_bound(tmp_path):
    root = tmp_path / "root"
    value = catalog.location_independent(
        {"inside": f"{root}/x", "sibling": f"{root}-old/x", "outside": "/opt/vendor/b.bin", "exact": str(root)}, root)
    assert value == {"inside": "<runtime-root>/x", "sibling": f"{root}-old/x",
                     "outside": "/opt/vendor/b.bin", "exact": "<runtime-root>"}


def test_resolved_paths_under_a_symlinked_root_are_relativized(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    value = catalog.location_independent({"declared": f"{link}/a", "resolved": f"{os.path.realpath(link)}/b"}, link)
    assert value == {"declared": "<runtime-root>/a", "resolved": "<runtime-root>/b"}


def test_colliding_path_keys_are_rejected(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="collide"):
        catalog.location_independent({f"{link}/a": 1, f"{real}/a": 2}, link)


def test_independent_audit_reproduces_the_catalog_identity(tmp_path):
    for value in (execution(tmp_path), {"code_sha256": "a" * 64}):
        assert audit.recipe_identity(RECIPE, value) == catalog.recipe_identity(RECIPE, value)


def test_catalog_fingerprints_are_identical_under_two_runtime_roots(tmp_path, monkeypatch):
    identities = []
    for root in (tmp_path / "a", tmp_path / "b/nested"):
        root.mkdir(parents=True)
        monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(root))
        catalog.probe.cache_clear()
        items = catalog.get_catalog({}, refresh=True,
                                    recipe_ids=[recipe["id"] for recipe, _ in catalog.recipe_definitions()])["items"]
        assert {item["execution"]["runtime_root"] for item in items} == {str(root)}
        identities.append({item["id"]: item["identity_sha256"] for item in items})
    catalog.probe.cache_clear()
    assert len(identities[0]) > 300 and identities[0] == identities[1]
