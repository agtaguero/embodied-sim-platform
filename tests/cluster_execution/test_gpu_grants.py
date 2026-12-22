"""A device grant outlives its worker lease and its candidate result."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from copy import deepcopy
import threading

import pytest

from local_platform.cluster_execution import AttemptStore
from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced
from local_platform.cluster_execution.protocol import AttemptProtocol
from tests.cluster_execution import test_executor as cluster
from tests.cluster_execution.test_profile_v2 import simpler_profile_document

rig = cluster.rig
CARD = "GPU-abcdef01-abcd-abcd-abcd-0123456789ab"
OTHER = "GPU-01234567-abcd-abcd-abcd-0123456789ab"


def prepared(store, run, pair=None, *, gpu=True):
    request = {"profile_id": "worker", "profile_sha256": "a" * 64,
        "image_digest": "registry/worker@sha256:" + "b" * 64, "handler": "cpu.probe", "payload": {},
        "requirements": {"cpu_slots": 1, "memory_mib": 512, "gpu_memory_mib": 1024 if gpu else 0,
                         "ephemeral_storage_mib": 1024},
        "callback_url": "https://controller.example", "deadline_seconds": 600}
    if pair:
        request.update(profile_id=pair.id, profile_sha256=pair.sha256, profile_snapshot=pair.snapshot(),
                       image_digest=pair.image, handler="service.native", requirements=pair.resources.to_dict(),
                       deadline_seconds=pair.wall_seconds)
    attempt = store.create(scope="test", run_id=run, namespace="tests", request=request)
    key = attempt["attempt_id"]
    store.submission_started(key)
    store.bind_job(key, "job-" + run)
    return key, {"fencing_token": attempt["fencing_token"], "pod_uid": "pod-" + run, "token": store.worker_token(key)}


def evidence(uuid=CARD, *, image="registry/worker@sha256:" + "b" * 64, cpu=1, ram=512):
    device = {"uuid": uuid, "memory_total_mib": 24564, "memory_free_mib": 22500}
    return {"schema": "sim-platform-bootstrap.v1", "cpu_slots": cpu, "cpu_quota_slots": cpu,
            "memory_limit_mib": ram, "gpu_devices": [device] if uuid else [], "image_digest": image,
            "cuda_visible_uuids": [uuid] if uuid else []}


def grant(store, request, data):
    key, auth = request
    return AttemptProtocol(store, None).start_worker(key, evidence=data, **auth)


def race(stores):
    requests = [prepared(store, "run-" + str(i)) for i, store in enumerate(stores)]
    barrier = threading.Barrier(len(stores))

    def run(store, request):
        barrier.wait(timeout=10)
        try:
            return grant(store, request, evidence())["accepted"]
        except AttemptFenced as exc:
            assert "GPU" in str(exc)
            return False

    with ThreadPoolExecutor(max_workers=len(stores)) as pool:
        results = list(pool.map(run, stores, requests))
    assert results.count(True) == 1
    for store, (key, _), won in zip(stores, requests, results):
        attempt = store.get(key)
        assert attempt["state"] == ("running" if won else "submitted")
        assert attempt["bootstrap"] == (evidence() if won else None)
    winner, loser = requests[results.index(True)], requests[results.index(False)]
    assert grant(stores[0], winner, evidence())["accepted"]
    assert grant(stores[0], loser, evidence(OTHER))["accepted"]


def test_same_gpu_concurrent_callbacks_have_one_owner(tmp_path):
    with closing(AttemptStore(tmp_path)) as store:
        race([store] * 4)


def test_same_gpu_concurrent_postgres_connections_have_one_owner(postgres_credentials, tmp_path):
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

    with ExitStack() as stack:
        stores = [stack.enter_context(closing(AttemptStore(
            tmp_path, database=PostgresAttemptDatabase(*postgres_credentials)))) for _ in range(3)]
        race(stores)


@pytest.mark.parametrize("device", [CARD[:12], "GPU-" + CARD[4:].replace("-", ""), "GPU-" + "x" * 36])
def test_abbreviated_or_noncanonical_id_cannot_bypass_an_existing_owner(tmp_path, device):
    with closing(AttemptStore(tmp_path)) as store:
        grant(store, prepared(store, "first"), evidence())
        next_task = prepared(store, "next")
        with pytest.raises(AttemptFenced, match="GPU"):
            grant(store, next_task, evidence(device))
        key, auth = next_task
        with pytest.raises(AttemptFenced, match="GPU"):
            store.start_worker(key, evidence=evidence(device), **auth)
        assert store.get(key)["bootstrap"] is None
        assert grant(store, next_task, evidence(OTHER))["accepted"]


@pytest.mark.parametrize("side", ["worker", "simulator"])
@pytest.mark.parametrize("fault", ["alias", "free-above-total", "undersized-card"])
def test_exclusive_pair_checks_the_actual_device_on_both_sides(rig, side, fault):
    pair = ClusterProfile.from_dict(simpler_profile_document(rig, "octo-small"))
    data = evidence(OTHER, image=pair.image, cpu=4, ram=16384)
    data["simulator"] = evidence(CARD, image=pair.snapshot()["topology"]["simulator_image"], cpu=2, ram=8192)
    part = data if side == "worker" else data[side]
    device = part["gpu_devices"][0]
    if fault == "alias":
        device["uuid"] = part["cuda_visible_uuids"][0] = (CARD if side == "worker" else OTHER)[:12]
    elif fault == "free-above-total":
        device["memory_free_mib"] = device["memory_total_mib"] + 1
    else:
        device["memory_total_mib"] = pair.gpu_class.memory_mib - 1
    attempt = prepared(rig.store, "pair", pair)
    with pytest.raises(AttemptFenced, match="GPU"):
        grant(rig.store, attempt, data)
    assert rig.store.get(attempt[0])["bootstrap"] is None
    assert grant(rig.store, prepared(rig.store, "retry"), evidence(CARD))["accepted"]


def test_incomplete_legacy_identity_keeps_the_gpu_pool_fenced_until_cleanup(tmp_path):
    from local_platform.cluster_execution.models import canonical_json

    with closing(AttemptStore(tmp_path)) as store:
        key, auth = first = prepared(store, "old")
        grant(store, first, evidence())
        old = evidence(CARD[:12])
        # Simulate an unreclaimed grant from an earlier writer in this test database.
        with store.transaction(attempt_id=key):
            store.database.execute("UPDATE remote_attempts SET bootstrap=? WHERE attempt_id=?",
                                   (canonical_json(old).decode(), key))
        later = prepared(store, "later")
        with pytest.raises(AttemptFenced, match="GPU"):
            grant(store, later, evidence(CARD))
        assert grant(store, prepared(store, "cpu", gpu=False), evidence(None))["accepted"]
        assert store.get(key)["bootstrap"] == old
        store.cancel(key)
        pod = {"metadata": {"name": "old", "uid": auth["pod_uid"]},
               "status": {"phase": "Failed", "containerStatuses": [{"state": {"terminated": {"exitCode": 143}}}]}}
        assert store.observe_pod(key, pod)
        store.mark_reclaimed(key)
        assert grant(store, later, evidence())["accepted"]


def test_aborted_grant_does_not_bind_or_reserve_any_device(tmp_path):
    with closing(AttemptStore(tmp_path)) as store:
        attempt = prepared(store, "aborted")
        with pytest.raises(RuntimeError, match="lost"):
            with store.transaction(attempt_id=attempt[0]):
                assert grant(store, attempt, evidence())["accepted"]
                raise RuntimeError("lost controller term")
        assert store.get(attempt[0])["pod_uid"] is None
        assert grant(store, prepared(store, "next"), evidence())["accepted"]


@pytest.mark.parametrize("device", ["GPU-", CARD + " ", CARD + "\n"])
def test_malformed_gpu_name_does_not_create_a_second_allocation(tmp_path, device):
    with closing(AttemptStore(tmp_path)) as store:
        attempt = prepared(store, "malformed")
        with pytest.raises(AttemptFenced, match="GPU"):
            grant(store, attempt, evidence(device))
        assert store.get(attempt[0])["bootstrap"] is None


@pytest.mark.parametrize("role", ["simulator", "policy"])
def test_undeclared_peer_cannot_reserve_a_card(tmp_path, role):
    with closing(AttemptStore(tmp_path)) as store:
        attempt = prepared(store, "hidden", gpu=False)
        with pytest.raises(AttemptFenced, match="topology"):
            grant(store, attempt, {**evidence(None), role: evidence()})
        assert grant(store, prepared(store, "next"), evidence())["accepted"]


@pytest.mark.parametrize("end", ["succeeded", "failed", "cancel"])
def test_peer_held_through_restart_and_released_only_after_both_exits(tmp_path, rig, end):
    pair = ClusterProfile.from_dict(simpler_profile_document(rig, "octo-small"))
    data = evidence(OTHER, image=pair.image, cpu=4, ram=16384)
    data["simulator"] = evidence(CARD, image=pair.snapshot()["topology"]["simulator_image"], cpu=2, ram=8192)
    directory = tmp_path / "recovery"
    with closing(AttemptStore(directory)) as store:
        key, auth = first = prepared(store, "paired", pair)
        assert grant(store, first, data)["accepted"]
        assert grant(store, first, data)["accepted"]
        with pytest.raises(AttemptFenced, match="replay"):
            grant(store, first, {**data, "cpu_slots": 8})
        later = prepared(store, "later")
        if end == "cancel":
            store.cancel(key)
        else:
            result = {"status": end, "cleanup_complete": True, "bootstrap": data}
            assert store.publish(key, result=result, **auth)["result"] == result
            assert store.publish(key, result=result, **auth)["result"] == result

    with closing(AttemptStore(directory)) as store:
        exited = {"name": "worker", "state": {"terminated": {"exitCode": 0}}}
        pod = {"metadata": {"name": "paired", "uid": auth["pod_uid"]},
               "spec": {"containers": [{"name": "worker"}, {"name": "simulator"}]},
               "status": {"phase": "Succeeded", "containerStatuses": [exited]}}
        assert not store.observe_pod(key, pod)
        with pytest.raises(AttemptConflict):
            store.mark_reclaimed(key)
        assert grant(store, prepared(store, "cpu", gpu=False), evidence(None))["accepted"]
        for uuid in (CARD, CARD.upper(), OTHER):
            with pytest.raises(AttemptFenced, match="GPU"):
                grant(store, later, evidence(uuid))
        pod["status"]["containerStatuses"].append({**exited, "name": "simulator"})
        assert store.observe_pod(key, pod)
        with pytest.raises(AttemptFenced, match="GPU"):
            grant(store, later, evidence())
        store.mark_reclaimed(key)
        assert grant(store, later, evidence())["accepted"]


def test_companion_cannot_take_a_granted_gpu_and_failed_pair_does_not_leak_other_device(rig):
    store = rig.store
    grant(store, prepared(store, "single"), evidence())
    pair = ClusterProfile.from_dict(simpler_profile_document(rig, "octo-small"))
    data = evidence(OTHER, image=pair.image, cpu=4, ram=16384)
    data["simulator"] = evidence(CARD, image=pair.snapshot()["topology"]["simulator_image"], cpu=2, ram=8192)
    pair_request = prepared(store, "pair", pair)
    with pytest.raises(AttemptFenced, match="GPU"):
        grant(store, pair_request, data)
    assert store.get(pair_request[0])["bootstrap"] is None
    assert grant(store, prepared(store, "other"), evidence(OTHER))["accepted"]
    data["simulator"] = evidence(OTHER.upper(), image=data["simulator"]["image_digest"], cpu=2, ram=8192)
    with pytest.raises(AttemptFenced, match="disjoint"):
        grant(store, pair_request, data)


@pytest.mark.parametrize("change", ["missing", "identity", "memory", "type"])
def test_result_must_echo_the_admitted_gpu_evidence(tmp_path, change):
    with closing(AttemptStore(tmp_path)) as store:
        key, auth = attempt = prepared(store, "result")
        data = evidence()
        grant(store, attempt, data)
        wrong = deepcopy(data)
        if change == "identity":
            wrong = evidence(OTHER)
        if change == "memory":
            wrong["gpu_devices"][0]["memory_free_mib"] -= 1
        if change == "type":
            wrong["cpu_slots"] = True
        result = {"status": "succeeded", "cleanup_complete": True}
        if change != "missing":
            result["bootstrap"] = wrong
        with pytest.raises(AttemptFenced, match="bootstrap"):
            store.publish(key, result=result, **auth)
        assert store.get(key)["result_sha256"] is None
        assert store.publish(key, result={**result, "bootstrap": data}, **auth)["state"] == "succeeded"
