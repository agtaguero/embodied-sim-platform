"""Release and rollback must respect the dispatcher's frozen profile identities."""

from contextlib import closing
from dataclasses import replace
from io import StringIO
import json
import sys

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterConfiguration, ClusterExecutor, ClusterProfile
from scripts.dev import check_release_model_bindings as bindings
from . import test_maniskill_pair_recovery as recovery, test_profile_v2 as profiles


rig, pairs, api_db = recovery.rig, recovery.pairs, recovery.api_db
IMAGE = "formal.invalid/worker@sha256:" + "e" * 64


def configuration(*workers):
    return dict(schema="sim-platform-cluster.v1", namespace="tests", callback_url="https://api/internal/v1",
                artifact_backend="s3", volumes=[], profiles=[p.snapshot() for p in workers])


def sized(*workers, capacity=1, serial=False):
    return dict(active_capacity=capacity, gpu_profile_digests=[p.sha256 for p in workers], serial_gpu=serial)


def task(profile, state="QUEUED"):
    return (state, "gpu" if profile.gpu_class else "cpu", profile.id, profile.sha256,
            bool(profile.policy), profile.gpu_class.sharing if profile.gpu_class else None)


@pytest.mark.parametrize("changed", ["primary", "peer", "budget"])
def test_replacement_needs_target_sizing_in_both_directions(pairs, changed):
    old = pairs.config.profiles["maniskill-ppo"]
    document = old.snapshot()
    if changed == "primary":
        document["image"] = IMAGE
    elif changed == "peer":
        document["topology"]["policy_image"] = IMAGE
    else:
        document["budgets"]["finalize_seconds"] += 1
    new = ClusterProfile.from_dict(document)
    for source, target in ((old, new), (new, old)):
        config = ClusterConfiguration.from_dict(configuration(target))
        with pytest.raises(ValueError, match="GPU pool"):
            bindings.check_pool(config, sized(source), [])
        # Stop dispatch, then size explicitly against the proposed values.
        bindings.check_pool(config, sized(capacity=0), [])
        bindings.check_pool(config, sized(source, capacity=0), [])
        bindings.check_pool(config, sized(target), [])


def test_release_requires_renderable_nodes_for_each_enabled_calibrated_profile(pairs):
    profile = pairs.config.profiles["maniskill-ppo"]
    config = ClusterConfiguration.from_dict(configuration(profile))
    pool = sized(profile)
    for mapping in ({}, {profile.sha256: {}}, {profile.sha256: {"node": "wrong"}}):
        with pytest.raises(ValueError, match="GPU"):
            bindings.check_pool(config, dict(pool, gpu_node_bindings=mapping), [])
    for mapping in (None, {profile.sha256: {"node": "a" * 64}}):
        bindings.check_pool(config, dict(pool, gpu_node_bindings=mapping), [])


@pytest.mark.parametrize("limit", [None, {}, {"node": 0}, {"node": True}, {"other": 1}])
def test_supported_api_requires_every_calibrated_node_budget(pairs, limit):
    profile = pairs.config.profiles["maniskill-ppo"]
    config = ClusterConfiguration.from_dict(configuration(profile))
    pool = dict(sized(profile), gpu_node_bindings={profile.sha256: {"node": "a" * 64}})
    bindings.check_pool(config, dict(pool, gpu_node_slots={"node": 1}), [])
    with pytest.raises(ValueError, match="GPU node"):
        bindings.check_pool(config, dict(pool, gpu_node_slots=limit), [])


def test_only_enabled_profiles_need_to_fit_and_serial_counts_jobs(pairs):
    one = pairs.config.profiles["maniskill-ppo"]
    two = ClusterProfile.from_dict(profiles.simpler_profile_document(pairs, "octo-small"))
    cpu = pairs.profile
    document = profiles.cpu_profile(cpu)
    document.update(id="single", gpu_class={"product": "fixture", "memory_mib": 16384},
                    placement={"priorityClassName": "sim-batch"}, resources=one.resources.to_dict())
    single = ClusterProfile.from_dict(document)
    config = ClusterConfiguration.from_dict(configuration(one, two, cpu, single))
    bindings.check_pool(config, sized(), [])
    bindings.check_pool(config, dict(active_capacity=1, gpu_profile_digests=[single.sha256]), [])
    bindings.check_pool(config, sized(one), [task(two)])
    bindings.check_pool(config, sized(one, two, capacity=2), [])
    with pytest.raises(ValueError, match="capacity"):
        bindings.check_pool(config, dict(sized(one, two, capacity=3), exclusive_gpu_capacity=1, paired_gpu_capacity=2), [])
    bindings.check_pool(config, sized(one, two, serial=True), [])
    with pytest.raises(ValueError, match="capacity"):
        bindings.check_pool(config, sized(one, two), [])
    with pytest.raises(ValueError, match="GPU pool"):
        bindings.check_pool(config, sized(one, cpu), [])


def test_frozen_profiles_survive_releases_unless_stranded_in_a_sized_queue(pairs):
    gpu = pairs.config.profiles["maniskill-ppo"]
    target = replace(gpu, image=IMAGE)
    config = ClusterConfiguration.from_dict(configuration(target))
    cpu = ClusterProfile.from_dict(profiles.cpu_profile(pairs.profile))
    bindings.check_pool(config, sized(target), [task(cpu), task(gpu, "STARTING"), task(gpu, "RUNNING")])
    for pool in [dict(active_capacity=1), dict(active_capacity=1, gpu_profile_digests=None)]:
        bindings.check_pool(config, pool, [task(gpu)])
    for pool in [sized(target), sized(capacity=0)]:
        with pytest.raises(ValueError, match="queued GPU"):
            bindings.check_pool(config, pool, [task(gpu)])


def test_same_card_queue_still_needs_calibration_on_a_legacy_pool(pairs):
    from .test_paired_gpu_dispatch import shared

    pair = ClusterProfile.from_dict(shared(profiles.simpler_profile_document(pairs, "octo-small")))
    config = ClusterConfiguration.from_dict(configuration(pair))
    with pytest.raises(ValueError, match="capacity"):
        bindings.check_pool(config, sized(pair), [task(pair)])
    with pytest.raises(ValueError, match="capacity"):
        bindings.check_pool(config, dict(sized(pair), paired_gpu_capacity=0, exclusive_gpu_capacity=1), [])
    paired_pool = dict(sized(pair), paired_gpu_capacity=1, exclusive_gpu_capacity=0)
    bindings.check_pool(config, paired_pool, [task(pair)])
    target = ClusterConfiguration.from_dict(configuration(replace(pair, image=IMAGE)))
    with pytest.raises(ValueError, match="queued GPU"):
        bindings.check_pool(target, dict(active_capacity=1, gpu_profile_digests=None), [task(pair)])


@pytest.mark.parametrize("state", ["QUEUED", "STARTING", "RUNNING"])
def test_legacy_requests_need_the_original_live_profile_even_for_cpu(pairs, state):
    gpu = pairs.config.profiles["maniskill-ppo"]
    for old in [pairs.profile, replace(pairs.profile, resources=gpu.resources, gpu_class=gpu.gpu_class)]:
        pool = dict(active_capacity=1, gpu_profile_digests=None)
        bindings.check_pool(ClusterConfiguration.from_dict(configuration(old)), pool, [task(old, state)])
        for target in [replace(old, image=IMAGE), replace(old, id="elsewhere")]:
            with pytest.raises(ValueError, match="live profile"):
                bindings.check_pool(ClusterConfiguration.from_dict(configuration(target)), pool, [task(old, state)])


@pytest.fixture
def api_guard(api_db, tmp_path, monkeypatch, capsys):
    check_pool = bindings.check_pool

    def check_read_only(config, pool, tasks):
        session = tasks.connection.execute("""SELECT current_user, current_setting('transaction_read_only'),
                                                     current_setting('transaction_isolation')""").fetchone()
        assert session == (api_db[1], "on", "repeatable read")
        check_pool(config, pool, tasks)

    def readback(before, after):
        request = dict(before=configuration(before), after=configuration(after))
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(request)))
        bindings.main()
        assert json.loads(capsys.readouterr().out) == {"protectedModels": 0}

    with closing(AttemptStore.from_environment(tmp_path)) as store:
        monkeypatch.setattr(bindings, "check_pool", check_read_only)
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
        monkeypatch.delenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE")
        yield store, readback


def test_api_role_checks_recalibration_and_old_queue_without_rewriting_either(pairs, api_guard):
    store, readback = api_guard
    old = pairs.config.profiles["maniskill-ppo"]
    target = replace(old, image=IMAGE)
    executor = ClusterExecutor(store, pairs.client, pairs.config)
    request = executor.frozen_request(handler="service.native", profile_id=old.id, payload=pairs.payload)
    update = "UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'"
    store.db.execute(update, ([old.sha256],))
    with pytest.raises(ValueError, match="GPU pool"):
        readback(old, target)
    queued = store.accept_task("native", "private-run", "private-key", request)
    store.db.execute(update, ([target.sha256],))
    with pytest.raises(ValueError, match="queued GPU"):
        readback(target, target)
    assert store.prepare_queued(pairs.config.namespace) is None
    assert store.task_detail(queued["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
    store.db.execute(update, ([old.sha256],))
    readback(target, old)
    attempt = store.prepare_queued(pairs.config.namespace)
    assert attempt["envelope"]["profile_sha256"] == old.sha256
    store.db.execute(update, ([target.sha256],))
    readback(old, target)
    store.mark_reclaimed(attempt["attempt_id"], failed_reason="stopped before dispatch")
    readback(old, target)


def test_only_dispatchable_legacy_tasks_keep_a_live_profile(rig, api_guard):
    store, readback = api_guard
    old = rig.profile
    target = replace(old, image=IMAGE)
    request = rig.executor.frozen_request(handler="cpu.probe", profile_id=old.id, payload={})
    expired = store.accept_task("test", "expired", "first", request)
    store.db.execute("UPDATE tasks SET queue_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s",
                     (expired["id"],))
    cancelled = store.accept_task("test", "cancelled", "second", request)
    store.request_cancel(cancelled["id"], project="default", actor="team", key="stop",
                         expected_revision=cancelled["revision"])
    readback(old, target)
    store.accept_task("test", "ready", "third", request)
    with pytest.raises(ValueError, match="QUEUED"):
        readback(old, target)
    attempt = store.prepare_queued(rig.config.namespace)
    with pytest.raises(ValueError, match="STARTING"):
        readback(old, target)
    store.mark_reclaimed(attempt["attempt_id"], failed_reason="stopped before dispatch")
    readback(old, target)
