"""Publish image-registered public ManiSkill inputs without accepting executable assets."""

from dataclasses import replace
from hashlib import sha256
from uuid import UUID
from zipfile import ZipFile

import pytest

from local_platform.cluster_execution import ClusterConfiguration, ClusterProfile
from local_platform.cluster_execution.artifact_store import maniskill_inputs as inputs, native_package, source_layout
from local_platform.cluster_execution.configuration import GPUClass
from local_platform.cluster_execution.generation_release import binding, worker_binding
from local_platform.execution_capacity.resources import Resources
from local_platform.generation import maniskill_source_package
from local_platform.generation_control.capabilities import declared_recipes


@pytest.fixture(scope="module")
def releases():
    rows = [r for r in declared_recipes() if r["provider"] == inputs.PROVIDER]
    gpu = GPUClass("test", "test", 8192, {"nvidia.com/gpu.product": "test",
                                         "execution.sim-platform.io/gpu-sharing": "exclusive"})
    profiles, routes, overrides, sources = {}, {}, {}, {}
    for recipe in rows:
        source_id = recipe["official_source_id"]
        index = sources.setdefault(source_id, len(sources) + 1)
        key = "public-" + str(index)
        if key not in profiles:
            layout = inputs.PREFIX + source_id
            source, _ = source_layout.registration(layout)
            package = dict(layout=layout, ref=f"artifact://default/{UUID(int=index)}@1", sha256=f"{index:064x}",
                           file_count=2, expanded_bytes=sum(row["size_bytes"] for row in source["files"].values()))
            profiles[key] = ClusterProfile(key, "test/gen@sha256:" + "a" * 64,
                                           ("generation.freeze", "cli.generation"), Resources(1, 4096, 4096, 8192),
                                           source_artifact=package, gpu_class=gpu)
        route = overrides[recipe["id"]] = "generation." + key
        routes[route] = key
    config = ClusterConfiguration("tests", "https://controller.example/internal/v1", profiles, (), routes=routes,
                                  artifact_backend="s3", generation_publication={
                                      "claim": "test-cache", "routes": overrides,
                                      "recipes": {row["id"]: "v1" for row in rows}})
    return config, rows


def select(config, recipe):
    return config.profiles[config.routes[config.generation_publication["routes"][recipe["id"]]]]


def test_all_public_recipes_share_inputs_only_within_each_demonstration(releases):
    config, rows = releases
    assert len(rows) == 31 and len(config.profiles) == 20
    assert sum(not p.source_artifact["layout"].startswith(inputs.PREFIX + "maniskill-public-")
               for p in config.profiles.values()) == 2
    keys, targets = {}, set()
    for recipe in rows:
        profile = select(config, recipe)
        published = binding(config, profile, recipe)
        identifier = recipe["official_source_id"]
        assert keys.setdefault(identifier, published["key"]) == published["key"]
        targets.add(published["target"])
        invocation = {"generation_release": published, "recipe_id": recipe["id"]}
        accepted = worker_binding(config, profile, "generation.freeze", invocation, lookup_recipe={recipe["id"]: recipe}.get)
        assert accepted["target"] == published["target"]
        assert source_layout.layout(profile.source_artifact["layout"]) == {
            "demonstrations": ".local-data/source-replay/" + identifier}
    assert len(set(keys.values())) == 20 and len(targets) == 31


def test_only_a_dedicated_publication_can_use_the_generation_volume_for_large_sources(releases):
    config, rows = releases
    recipe = max(rows, key=lambda r: select(config, r).source_artifact["expanded_bytes"])
    old = select(config, recipe)
    assert old.source_artifact["expanded_bytes"] > 1024**2
    profile = replace(old, resources=replace(old.resources, ephemeral_storage_mib=1))
    profiles = {**config.profiles, profile.id: profile}
    small = replace(config, profiles=profiles)
    published = binding(small, profile, recipe)
    invocation = {"generation_release": published, "recipe_id": recipe["id"]}
    accepted = worker_binding(small, profile, "generation.freeze", invocation, lookup_recipe={recipe["id"]: recipe}.get)
    assert accepted["claim"] == small.generation_publication["claim"]
    with pytest.raises(ValueError):
        worker_binding(small, profile, "generation.freeze", {}, lookup_recipe={recipe["id"]: recipe}.get)
    for change in ({"generation_publication": None},
                   {"generation_publication": {"claim": "unbound", "recipes": {}}},
                   {"profiles": {**profiles, profile.id: replace(profile, handlers=(*profile.handlers, "service.native"))}}):
        with pytest.raises(ValueError, match="source.*storage"):
            replace(small, **change)


def test_reject_cross_source_preset_and_unallocated_device_before_freezing(releases):
    config, rows = releases
    recipe = next(r for r in rows if r["task_id"] == "PickCube-v1" and "teleop" in r["id"])
    other = next(r for r in rows if r["task_id"] == recipe["task_id"] and "motionplanning" in r["id"])
    profile = select(config, recipe)
    for change in (dict(official_source_id=other["official_source_id"]), dict(provider="maniskill_source_replay"),
                   dict(replay_preset=other["replay_preset"]), dict(control_mode="other"), dict(robot_id="other"),
                   dict(method="other"), dict(backend_id="other"), dict(task_id="other"), dict(benchmark_id="other")):
        with pytest.raises(ValueError, match="ManiSkill"):
            binding(config, profile, dict(recipe, **change))
    for package in (None, select(config, other).source_artifact, dict(profile.source_artifact, file_count=3),
                    dict(profile.source_artifact, expanded_bytes=123)):
        with pytest.raises(ValueError, match="ManiSkill"):
            binding(config, replace(profile, source_artifact=package), recipe)
    cpu = replace(profile, resources=replace(profile.resources, gpu_memory_mib=0), gpu_class=None)
    with pytest.raises(ValueError, match="GPU"):
        binding(config, cpu, recipe)
    with pytest.raises(ValueError, match="Unregistered"):
        source_layout.registration(inputs.PREFIX + "../trajectory.h5")


def test_archive_checks_member_hashes_and_rejects_payload_injection(tmp_path, monkeypatch, releases):
    config, rows = releases
    profile = select(config, rows[0])
    layout = profile.source_artifact["layout"]
    source, presets = source_layout.registration(layout)
    root = tmp_path / "installation"
    directory = root / inputs.mounts(source)["demonstrations"]
    directory.mkdir(parents=True)
    contents = {"trajectory.h5": b"fixture", "trajectory.json": b"{}"}
    files = {}
    for name, data in contents.items():
        (directory / name).write_bytes(data)
        files[name] = {"size_bytes": len(data), "sha256": sha256(data).hexdigest()}
    (directory / "libPhysXGpu_64.so").write_bytes(b"unrelated")
    registered = dict(source, files=files), presets
    monkeypatch.setattr(inputs, "registration", lambda _root, name: registered)
    package = tmp_path / "inputs.zip"
    report = maniskill_source_package.prepare(root, source["id"], package)
    assert report["file_count"] == 2 and report["layout"] == layout
    with ZipFile(package) as zip_file:
        assert sorted(zip_file.namelist()) == ["demonstrations/" + name for name in contents]
    unpacked = tmp_path / "unpacked"
    for _ in range(2):
        native_package.unpack(package, unpacked, report, lambda: None, registered)
    assert (unpacked / "demonstrations/trajectory.h5").read_bytes() == b"fixture"
    (unpacked / "demonstrations/trajectory.h5").write_bytes(b"changed")
    with pytest.raises(ValueError):
        native_package.unpack(package, unpacked, report, lambda: None, registered)
    (directory / "trajectory.h5").write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        maniskill_source_package.prepare(root, source["id"], tmp_path / "changed.zip")
    assert not (tmp_path / "changed.zip").exists()
    with ZipFile(package, "a") as archive:
        archive.writestr("demonstrations/libPhysXGpu_64.so", b"x")
    changed = dict(report, file_count=3, expanded_bytes=report["expanded_bytes"] + 1)
    with pytest.raises(ValueError, match="complete registered"):
        native_package.unpack(package, tmp_path / "new", changed, lambda: None, registered)
    assert not (tmp_path / "new").exists()
