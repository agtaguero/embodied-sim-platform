from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
import os
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from local_platform.cluster_execution.artifacts import canonical, digest, OBJECT_SCHEMA
from local_platform.cluster_execution.artifact_store.generation_cache import pin, prepare, reclaim
from local_platform.cluster_execution.generation_release import binding, require_publication, retire_cache, worker_binding
from local_platform.generation.contracts import GenerationRequest
from local_platform.generation_control.capabilities import declared_recipe
from local_platform.generation_control.plan_checks import GenerationPlanChecks
from tests.cluster_execution import test_executor as cluster

rig = cluster.rig


@pytest.mark.parametrize("lost", [False, True])
def test_publish_continues_after_error_record_failure_only_while_owner(tmp_path, caplog, lost):
    from local_platform.generation_control import releases

    controller = object.__new__(releases.GenerationReleases)
    controller.stop = Event()
    controller.config = SimpleNamespace(generation_publication={"recipes": {"first": "1", "second": "2"}})
    calls = []
    controller.selected = lambda name: (None, None, {"target": name})
    controller.task = lambda _: {"status": "SUCCEEDED"}

    def submit(_, selected):
        calls.append(selected["target"])
        if len(calls) == 1:
            raise OSError("private destination")

    def write(*_):
        if lost:
            raise releases.ControllerTermLost("term ended")
        raise OSError("private record path")

    controller.publish = submit
    controller.service = SimpleNamespace(root=tmp_path, records=SimpleNamespace(write=write))
    controller._publish_versions()
    assert calls == (["first"] if lost else ["first", "second"])
    assert "private" not in caplog.text
    if not lost:
        assert "record" in caplog.text


def test_concurrent_publication_atomicity_and_reader_lifetime(tmp_path):
    release = {"key": "d" * 64}
    payload = {"model_inputs": {"content_sha256": "e" * 64}}
    opened, finish = Event(), Event()
    calls = []

    def fetch(path):
        calls.append(path)
        (path / "model").mkdir()
        (path / "model" / "weights").write_bytes(b"fixed weights")
        opened.set()
        assert finish.wait(5)
        return {"fixed_download_bytes": 13}

    entry = tmp_path / release["key"]
    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(prepare, tmp_path, release, payload, fetch)
        assert opened.wait(5)
        two = pool.submit(prepare, tmp_path, release, payload, fetch)
        with pytest.raises(FileNotFoundError):
            with pin(entry, release, verify=True):
                pass
        finish.set()
        first, second = one.result(5), two.result(5)
    assert len(calls) == 1 and first[0] == second[0]
    assert [first[1]["fixed_download_bytes"], second[1]["fixed_download_bytes"]] == [13, 0]
    authenticated = {**release, "seal_sha256": digest(first[0])}
    with pin(entry, authenticated, verify=True):
        with pytest.raises(BlockingIOError):
            reclaim(tmp_path, release["key"])
    weight = entry / "model" / "weights"
    old = weight.stat()
    weight.write_bytes(b"wrong weights")
    os.utime(weight, ns=(old.st_atime_ns, old.st_mtime_ns))
    with pytest.raises(ValueError, match="改变"):
        with pin(entry, authenticated, verify=True):
            pass
    # An authenticated new publication repairs from the original object.
    seal, stages = prepare(tmp_path, release, payload, fetch)
    assert stages["fixed_download_bytes"] == 13 and len(calls) == 2
    assert digest(seal) == authenticated["seal_sha256"]
    with pin(entry, authenticated, verify=True):
        assert weight.read_bytes() == b"fixed weights"
    reclaim(tmp_path, release["key"])
    assert not entry.exists()


def test_malformed_seal_rejects_admission_and_rebuilds_from_the_registered_version(tmp_path):
    binding = {"key": "a" * 64}
    payload = {"source_inputs": {"content_sha256": "b" * 64}}
    runs = []
    def fill(_):
        runs.append(True)
        return {"fixed_download_bytes": 0}

    original, _ = prepare(tmp_path, binding, payload, fill)
    entry = tmp_path / binding["key"]
    (entry / "seal.json").write_text("[]")
    with pytest.raises(ValueError, match="seal"):
        with pin(entry, {**binding, "seal_sha256": digest(original)}, verify=True):
            pass
    restored, _ = prepare(tmp_path, binding, payload, fill)
    assert restored == original and len(runs) == 2
    (entry / "seal.json").write_bytes(canonical({**restored, "source": "c" * 64}))
    repaired, _ = prepare(tmp_path, binding, payload, fill)
    assert repaired["source"] == payload["source_inputs"]["content_sha256"] and len(runs) == 3


def test_failed_admission_updates_other_catalog_replicas_until_verified_repair(tmp_path, monkeypatch):
    from local_platform.generation_control import releases
    from local_platform.generation_control.records import GenerationRecords

    selected = {"key": "1" * 64, "target": "2" * 64}
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(releases, "CACHE_MOUNT", str(cache))
    records_root = tmp_path / "records"
    def replica():
        obj = object.__new__(releases.GenerationReleases)
        obj.service = SimpleNamespace(root=records_root, records=GenerationRecords(records_root))
        return obj

    seal, _ = prepare(cache, selected, {}, lambda path: {})
    release = {**selected, "seal_sha256": digest(seal)}
    entry = cache / selected["key"]
    held = cache / "original"
    entry.rename(held)
    entry.mkdir()
    (entry / "seal.json").write_bytes(canonical(seal))
    (entry / "source").mkdir()
    (entry / "source" / "changed").touch()
    for admission in (True, False, True):
        with pytest.raises(HTTPException, match="损坏") as problem:
            replica().check_input(selected, release, admission=admission)
        assert problem.value.status_code == 409
    entry.rename(cache / "damaged")
    held.rename(entry)
    replica().check_input(selected, release, admission=False)
    replica().check_input(selected, release, admission=True)
    marker = records_root / "release-input-health" / (selected["target"] + ".json")
    assert replica().service.records.read(marker) == {"seal_sha256": release["seal_sha256"], "failed": False}


def test_input_failure_has_no_visible_version(tmp_path):
    def interrupted(path):
        (path / "source").mkdir()
        raise ValueError("registered source digest mismatch")

    with pytest.raises(ValueError, match="digest"):
        prepare(tmp_path, {"key": "a" * 64}, {}, interrupted)
    assert [p.suffix for p in tmp_path.iterdir()] == [".lock"]


def test_recipe_source_weight_profile_and_namespace_fence_each_release():
    recipe = declared_recipe("maniskill.PickCube-v1.script.v1")
    profile = SimpleNamespace(id="panda", image="image@sha256:" + "1" * 64, external_host=None,
                              handlers=["generation.freeze", "cli.generation"], source_artifact=None,
                              model_artifact={"ref": "fixed@1", "sha256": "a" * 64})
    cfg = SimpleNamespace(generation_publication={"claim": "project-cache", "recipes": {recipe["id"]: "r1"}},
                          namespace="project-a", profiles={profile.id: profile}, routes={"generation." + recipe["provider"]: profile.id},
                          immutable_input_identity=lambda selected: digest(vars(selected)))
    original = binding(cfg, profile, recipe)
    invocation = {"recipe_id": recipe["id"], "generation_release": original}
    prepared = worker_binding(cfg, profile, "generation.freeze", invocation, lookup_recipe=declared_recipe)
    assert prepared["claim"] == "project-cache"
    with pytest.raises(ValueError, match="当前发布版本仍引用此输入"):
        retire_cache(None, cfg, original["key"], lookup_recipe=declared_recipe)
    with pytest.raises(ValueError, match="配方目录"):
        worker_binding(cfg, profile, "generation.freeze", invocation, lookup_recipe=None)
    cfg.generation_publication["recipes"][recipe["id"]] = "r2"
    new = binding(cfg, profile, recipe)
    assert new["target"] != original["target"] and new["key"] == original["key"]
    with pytest.raises(ValueError, match="已改变"):
        worker_binding(cfg, profile, "generation.freeze", invocation, lookup_recipe=declared_recipe)
    versions = []
    for attr, value in [("source_artifact", {"ref":"custom@2","sha256":"f" * 64}),
                        ("model_artifact", {"ref":"fixed@2","sha256":"b" * 64}), ("image","other@sha256:"+"2"*64)]:
        changed = deepcopy(profile)
        setattr(changed, attr, value)
        versions.append(binding(cfg, changed, recipe))
    cfg.namespace = "project-b"
    versions.append(binding(cfg, profile, recipe))
    assert len({v["key"] for v in [new, *versions]}) == 5
    assert len({v["target"] for v in [new, *versions]}) == 5


def test_one_drawer_mount_cannot_publish_the_other_task_or_reuse_its_release():
    opening, closing, pool = (declared_recipe("robocasa." + task) for task in (
        "OpenDrawer.mimicgen.v1", "CloseDrawer.mimicgen.v1", "OpenDrawer.mimicgen.public.v1"))
    assert opening["provider"] == closing["provider"]
    source = {"layout": "robocasa-mimicgen/OpenDrawer", "sha256": "d" * 64}
    profile = SimpleNamespace(id="drawers", image="image@sha256:" + "1" * 64, external_host=None,
                              handlers=["generation.freeze", "cli.generation"], source_artifact=source, model_artifact=None)
    rows = [opening, closing, pool]
    cfg = SimpleNamespace(generation_publication={"claim": "cache", "recipes": {r["id"]: "r1" for r in rows}},
                          namespace="test", routes={"generation." + r["provider"]: profile.id for r in rows},
                          immutable_input_identity=lambda _: source)
    current = binding(cfg, profile, opening)
    with pytest.raises(ValueError, match="固定来源"):
        binding(cfg, profile, closing)
    with pytest.raises(ValueError, match="固定来源"):
        binding(cfg, profile, dict(opening, official_source_id=closing["official_source_id"]))
    # Public-pool preparation uses the same official files but separate runtime evidence.
    public = binding(cfg, profile, pool)
    assert public["target"] != current["target"] and public["key"] == current["key"]
    source["layout"] = "robocasa-mimicgen/CloseDrawer"
    assert binding(cfg, profile, closing)["key"] != current["key"]
    with pytest.raises(ValueError, match="固定来源"):
        worker_binding(cfg, profile, "generation.freeze", {"generation_release": current,
                       "recipe_id": current["recipe_id"]}, lookup_recipe=declared_recipe)


def test_stale_browser_selection_is_rejected_before_enqueue():
    checks = object.__new__(GenerationPlanChecks)
    checks.service = SimpleNamespace(_idempotent=lambda *args: None)
    checks.check_key = lambda *args: False
    checks.target = lambda recipe: ("route", "profile", "2" * 64)
    request = GenerationRequest(recipe_id="recipe")
    assert "recipe_target" not in request.model_dump()
    with pytest.raises(HTTPException) as caught:
        checks.submit({**request.model_dump(), "recipe_target": "1" * 64}, "old-tab")
    assert caught.value.status_code == 409


@pytest.mark.parametrize("publisher", [False, True])
def test_prepared_pod_mounts_siblings_and_keeps_attempt_writes_private(rig, monkeypatch, publisher):
    attempt = deepcopy(cluster.submit(rig))
    monkeypatch.setattr(rig.executor, "configuration", replace(rig.config, artifact_backend="s3", volumes=(),
                        callback_url="https://controller.example/internal/v1"))
    envelope = attempt["envelope"]
    envelope["handler"] = "generation.freeze" if publisher else "cli.generation"
    envelope["payload"] = {"schema": OBJECT_SCHEMA, "prepared_generation": {"claim":"inputs-project", "key":"a"*64},
                           "model_inputs": {"content_sha256": "b" * 64}, "input_subdirectory": "bundle"}
    monkeypatch.setattr(rig.store, "manifest", lambda _: None)
    spec = rig.executor._manifest(attempt)["spec"]["template"]["spec"]
    worker, init = spec["containers"][0], spec["initContainers"][0]
    mounts = {m["mountPath"]: m for m in worker["volumeMounts"]}
    assert "/inputs" not in mounts
    for path in ("/inputs/bundle", "/inputs/generation-input-stage.json", "/inputs/model", "/var/run/sim-generation-inputs"):
        assert mounts[path]["readOnly"] and mounts[path]["subPath"]
    assert not mounts["/outputs"].get("readOnly")
    init_cache = next(m for m in init["volumeMounts"] if m["name"] == "generation-cache")
    assert init_cache["readOnly"] == (not publisher) and ("subPath" in init_cache) == (not publisher)
    assert worker["securityContext"]["readOnlyRootFilesystem"] and init["securityContext"]["readOnlyRootFilesystem"]


def test_dispatch_reads_only_the_published_attestation_and_rejects_substitution():
    execution = {"provider": "native", "fixed_model": "registered"}
    release = {"recipe_id": "fixture", "target": "1" * 64, "version":"1", "key": "2" * 64,
               "seal_sha256": "3" * 64, "execution_sha256": digest(execution)}
    body = {"generation_release": release, "recipe": {"dependencies_ready": True, "execution": execution}}
    data = canonical(body)
    row = {"path": "attempt-result.json", "size_bytes": len(data), "sha256": digest(body)}
    completion = {"artifact_ref": "fixed@1", "artifact_manifest_sha256": "4" * 64, "result_file": row}
    current = {"completion": completion}
    db = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: current))
    store = SimpleNamespace(db=db, unit_of_work=lambda **kwargs: nullcontext())
    files = [{**row, "object_key": "evidence", "version_id": "fixed-version"}]
    def read(key, version, size, sha, *, output):
        assert (key, version, size, sha) == ("evidence", "fixed-version", len(data), digest(body))
        output.write(data)
    executor = SimpleNamespace(store=store, artifacts=SimpleNamespace(objects=SimpleNamespace(exact=read),
              resolve=lambda project, ref: {"sha256": completion["artifact_manifest_sha256"], "files": files}))
    prepared = {**release, "claim": "inputs-project"}
    profile = SimpleNamespace(sha256="5"*64)
    require_publication(executor, profile, prepared)
    with pytest.raises(ValueError, match="原生检查"):
        require_publication(executor, profile, {**prepared, "execution_sha256": "6"*64})
    current = None
    with pytest.raises(ValueError, match="项目"):
        require_publication(executor, profile, prepared)


def test_legacy_publication_remains_usable_after_repair_and_failed_transfer(tmp_path):
    from local_platform.cluster_execution.artifact_store.generation_cache import tree_stamp
    key = "a" * 64
    entry = tmp_path / key
    source = entry / "source"
    source.mkdir(parents=True)
    (source / "input").write_bytes(b"fixed")
    stamp, count = tree_stamp(entry)
    legacy = {"schema": "generation-input-seal.v1", "key": key, "tree_sha256": stamp,
              "files": count, "source": None, "model": None}
    (entry / "seal.json").write_bytes(canonical(legacy))
    frozen = {"key": key, "seal_sha256": digest(legacy)}
    (source / "input").write_bytes(b"corrupt")
    def interrupted(path):
        raise OSError("temporary storage failure")
    with pytest.raises(OSError):
        prepare(tmp_path, {"key": key}, {}, interrupted)
    assert (entry / "seal.json").read_bytes() == canonical(legacy)
    def restore(path):
        (path / "source").mkdir()
        (path / "source/input").write_bytes(b"fixed")
        (path / "source/input").chmod(0o600)
        return {}
    current, _ = prepare(tmp_path, {"key": key}, {}, restore)
    assert current["schema"] == "generation-input-seal.v2"
    with pin(entry, frozen, verify=True) as receipt:
        assert digest(receipt) == frozen["seal_sha256"] and (source / "input").stat().st_mode & 0o040
