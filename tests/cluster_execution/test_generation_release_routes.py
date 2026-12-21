"""Exercise publication routing across registered tasks sharing a single provider and image."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException

from local_platform.cluster_execution import ClusterConfiguration, ClusterProfile
from local_platform.cluster_execution.generation_release import binding, retire_cache, worker_binding
from local_platform.cluster_execution.protocol import AttemptProtocol
from local_platform.execution_capacity.resources import Resources
from local_platform.generation_control.capabilities import declared_recipe, declared_recipes
from local_platform.generation_control.releases import GenerationReleases


@pytest.fixture
def suites():
    rows = [r for r in declared_recipes() if r["provider"] == "libero_suite_source_replay"]
    assert len(rows) == 4
    profiles, routes, overrides = {}, {}, {}
    for i, r in enumerate(rows, 1):
        name = f"libero-{i}"
        package = dict(layout="libero-suite/" + r["official_source_id"],
                       ref=f"artifact://default/{UUID(int=i)}@1", sha256=str(i) * 64, file_count=2, expanded_bytes=4096)
        profiles[name] = ClusterProfile(name, "test/replay@sha256:" + "a" * 64,
                                        ("generation.freeze", "cli.generation"), Resources(1, 2048, 0, 8192),
                                        source_artifact=package)
        overrides[r["id"]] = "generation." + name
        routes[overrides[r["id"]]] = name
    routes["generation.libero_suite_source_replay"] = "libero-1"
    config = ClusterConfiguration("tests", "https://controller.example/internal/v1", profiles, (), routes=routes,
                                  artifact_backend="s3",
                                  generation_publication={"claim": "test-cache", "recipes": {r["id"]: "v1" for r in rows}})
    return rows, config, overrides


def _select(config, row):
    runner = SimpleNamespace(executor=AttemptProtocol(None, config, lookup_recipe=declared_recipe))
    return GenerationReleases.selected(SimpleNamespace(config=config, runner=runner), row["id"])


def _routed(config, routes):
    return replace(config, generation_publication={**config.generation_publication, "routes": routes})


def test_provider_only_route_rejects_a_different_source_before_publication(suites):
    rows, cfg, _ = suites
    route, profile, first = _select(cfg, rows[0])
    assert route == "generation.libero_suite_source_replay"
    assert first == binding(cfg, profile, rows[0])
    with pytest.raises(HTTPException) as exc:
        _select(cfg, rows[1])
    assert exc.value.status_code == 409 and "LIBERO" in exc.value.detail
    for change in (dict(task_id=rows[1]["task_id"]), dict(official_source_id=rows[1]["official_source_id"]),
                   dict(benchmark_id="other"), dict(provider="other")):
        with pytest.raises(ValueError):
            binding(cfg, profile, dict(rows[0], **change))
    with pytest.raises(ValueError, match="LIBERO"):
        binding(cfg, replace(profile, source_artifact=None), rows[0])


def test_four_sources_share_one_image_with_separate_admission_and_retention(suites):
    rows, cfg, routes = suites
    legacy = _select(cfg, rows[0])
    config = _routed(cfg, routes)
    selected = [_select(config, row) for row in rows]
    assert len({p.image for _, p, _ in selected}) == 1
    assert len({item["target"] for _, _, item in selected}) == len({item["key"] for _, _, item in selected}) == 4
    for row, (route, profile, item) in zip(rows, selected, strict=True):
        assert route == routes[row["id"]] and profile.id == config.routes[route]
        assert profile.source_artifact["layout"] == "libero-suite/" + row["official_source_id"]
        invocation = {"recipe_id": row["id"], "generation_release": item}
        assert worker_binding(config, profile, "generation.freeze", invocation, lookup_recipe=declared_recipe) == {
            **item, "claim": "test-cache"}
        release = dict(item, seal_sha256="9" * 64, execution_sha256="8" * 64)
        assert worker_binding(config, profile, "cli.generation", {"generation_release": release},
                              lookup_recipe=declared_recipe) == {**release, "claim": "test-cache"}
        with pytest.raises(ValueError, match="仍引用"):
            retire_cache(None, config, item["key"], lookup_recipe=declared_recipe)

    # A new route invalidates admission even if its immutable bytes can be reused.
    _, profile, new = selected[0]
    assert legacy[1].sha256 == profile.sha256
    assert legacy[2]["key"] == new["key"] and legacy[2]["target"] != new["target"]
    stale = {"recipe_id": rows[0]["id"], "generation_release": new}
    with pytest.raises(ValueError, match="已改变"):
        worker_binding(cfg, profile, "generation.freeze", stale, lookup_recipe=declared_recipe)
    with pytest.raises(ValueError):
        worker_binding(config, selected[1][1], "generation.freeze", stale, lookup_recipe=declared_recipe)
    # Unchanged provider routes still resolve exactly as before alongside overrides.
    assert _select(_routed(cfg, dict(list(routes.items())[1:])), rows[0]) == legacy


def test_publication_overrides_require_published_recipes_and_explicit_routes(suites):
    rows, cfg, routes = suites
    for invalid in (None, [], {"unknown": routes[rows[0]["id"]]}, {rows[0]["id"]: "missing"},
                    {rows[0]["id"]: ["unhashable"]}):
        with pytest.raises(ValueError, match="route"):
            _routed(cfg, invalid)
    swapped = _routed(cfg, {rows[0]["id"]: routes[rows[1]["id"]]})
    with pytest.raises(HTTPException) as exc:
        _select(swapped, rows[0])
    assert exc.value.status_code == 409 and "LIBERO" in exc.value.detail
