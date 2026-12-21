"""Replay task details and exercise the physical UUID lock with a private SQLite ledger."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import sys
from threading import Barrier
from uuid import UUID

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterProfile
from local_platform.cluster_execution.ledger.task_repository import TaskRepository
from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced
from scripts.dev import audit_gpu_pair as audit, check_gpu_pair as check
from scripts.dev.configure_cluster_pools import capacity_plan
from tests.cluster_execution import test_gpu_grants as grants, test_gpu_pair_cancellation as cancellations
from tests.cluster_execution import test_gpu_pair_observations as records

candidate = records.candidate
pair_run = records.pair_run
trial = records.trial
observed = records.observed
qualified_records = records.qualified_records


def task(observed, number, **changes):
    row = dict(id=str(UUID(int=number)), status="QUEUED", desired_state="RUN", pool_id="gpu", current_attempt_id=None,
               profile_digest=observed[4]["exclusive_profile_sha256"], queue_deadline_at=records.stamp(34),
               created_at=records.stamp(27), updated_at=records.stamp(27), source_id="private-source")
    return {**TaskRepository.public(row), "attempts": [], **changes}


def history(qualified, end="succeeded"):
    if end == "cancelled":
        return cancellations.cancellation(qualified)
    observed, site = qualified
    jobs = records.job_observations(observed)
    if end == "failed":
        status = observed[7]["items"][0]["status"]
        status["phase"] = "Failed"
        status["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 137
        jobs["finished_job"]["status"] = {"failed": 1, "conditions": [{"type": "Failed", "status": "True"}]}
    drained = records.samples.inventory()
    drained["metadata"]["resourceVersion"] = "drain"
    return observed, dict(**site, **jobs, drained_node=deepcopy(observed[0]), drained_pods=drained)


@pytest.mark.parametrize("end", ["succeeded", "failed", "cancelled"])
def test_batch_charges_both_units_once_and_waits_for_the_same_drain(qualified_records, end):
    if end == "failed":
        records.select_pair(qualified_records[0], "pi05-robodojo")
    args, options = history(qualified_records, end)
    queue = [task(args, 1), task(args, 1), task(args, 2)]
    options.update(queued_tasks=queue, queue_at=records.stamp(32))
    drained = options.pop("drained_pods")
    held = audit.audit(*args, **options)["queue_projection"]
    assert held["projected_position"] is None and held["shared_units"] == held["physical_cards"] == 0
    assert held["decisions"][0] == held["decisions"][2] == {"state": "waiting-for-pair"}
    options["drained_pods"] = drained
    # A hard selector excludes this card. The same frozen profile can still use an independent whole-device node.
    waiting = records.samples.exclusive_waiter()
    drained["items"].append(waiting)
    whole = deepcopy(args[0])
    whole["metadata"].update(name="other", uid="other-uid")
    whole["metadata"]["labels"].update({check.MODE: "exclusive", check.GPU + ".count": "2",
                                        check.GPU + ".replicas": "1", check.GPU + ".sharing-strategy": "none"})
    for key in ("capacity", "allocatable"):
        resources = whole["status"][key]
        resources[check.GPU] = resources.pop(check.SHARED)
    profile = ClusterProfile.from_dict(args[2])
    plan = capacity_plan([whole, args[0]], [profile], 0, 0)
    assert plan["active_capacity"]["gpu"] == 2
    assert plan["gpu_profiles"][profile.id]["fitting_nodes"] == ["other"]
    before = deepcopy((args, options))
    result = audit.audit(*args, **options)
    assert before == (args, options)
    assert result["queue_projection"] == {
        "admission": False, "reuse_authorized": False, "projected_position": 1, "physical_cards": 1, "shared_units": 2,
        "decisions": [{"state": "projected-demand"}, {"state": "same-task", "position": 1},
                      {"state": "waiting-for-pair"}],
    }
    assert not result["admission"] and not result["reuse_authorized"]
    if end != "succeeded":
        assert any(result["exit_codes"].values())
    waiting["spec"].pop("nodeSelector")
    assert audit.audit(*args, **options)["queue_projection"]["projected_position"] is None
    args[7]["items"][0]["status"]["containerStatuses"].pop()
    with pytest.raises(ValueError):
        audit.audit(*args, **options)


def test_queue_snapshot_preserves_existing_blockers_and_frozen_identity(qualified_records):
    args, options = history(qualified_records)
    tasks = [task(args, 1, profile_digest="f" * 64), task(args, 2, desired_state="CANCEL"),
             task(args, 3, queue_deadline_at=records.stamp(32)), task(args, 4, attempts=[dict(cleanup_complete=0)]),
             task(args, 5, dispatch_blocker="GPU_PROFILE_NOT_SIZED"), task(args, 6, attempts=[dict(cleanup_complete=1)])]
    with pytest.raises(ValueError, match="after the trial"):
        audit.audit(*args, **options, queued_tasks=tasks, queue_at=records.stamp(30))
    result = audit.audit(*args, **options, queued_tasks=tasks, queue_at=records.stamp(32))
    queue = result["queue_projection"]
    assert queue["projected_position"] == 6
    assert [d["state"] for d in queue["decisions"]] == [
        "outside-reviewed-profile", "not-queued", "outside-queue-window", "unconfirmed-prior-cleanup",
        "dispatch-blocked", "projected-demand",
    ]
    tasks.append(task(args, 6, current_attempt_id="new"))
    with pytest.raises(ValueError, match="Conflicting"):
        audit.audit(*args, **options, queued_tasks=tasks, queue_at=records.stamp(32))


def test_saved_task_detail_replay_never_prints_sources_or_identifiers(qualified_records, tmp_path, monkeypatch, capsys):
    args, options = history(qualified_records)
    queued = task(args, 1)
    keys = ("node", "plugin", "profile", "witness", "active-pods", "final-node", "finished-pods")
    files = dict(zip(keys, (*args[:3], *args[4:]), strict=True), **options, queued_task=queued)
    argv = ["audit", "--reserve-vram-mib", "4096", "--protect-namespace", files.pop("protected_namespaces")[0]]
    for name, data in files.items():
        path = tmp_path / name
        path.write_text(json.dumps(data))
        argv.extend(["--" + name.replace("_", "-"), str(path)])
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        audit.main()
    assert not capsys.readouterr().out
    argv.extend(["--queue-at", records.stamp(32)])
    audit.main()
    text = capsys.readouterr().out
    assert json.loads(text)["queue_projection"]["shared_units"] == 2
    assert not any(v in text for v in (queued["id"], queued["source_id"], args[4]["gpu_uuid"]))


def test_uuid_lock_serializes_pair_replays_and_survives_partial_exit(qualified_records, tmp_path):
    args, options = history(qualified_records, "failed")
    assert audit.audit(*args, **options)["drain"]["state"] == "matches-observations"
    profile = ClusterProfile.from_dict(args[2])
    data = args[4]["evidence"]
    with closing(AttemptStore(tmp_path)) as store:
        requests = [grants.prepared(store, name, profile) for name in ("one", "two")]
        for request in requests:
            # The business protocol must still reject this topology.
            with pytest.raises(AttemptFenced, match="disjoint"):
                grants.grant(store, request, data)
            store.freeze_manifest(request[0], options["active_job"])
        barrier = Barrier(4)

        def claim(request):
            key, auth = request
            barrier.wait(timeout=10)
            try:
                # Test the storage layer alone with the same physical UUID on both sides.
                return store.start_worker(key, **auth, evidence=data)["attempt_id"]
            except AttemptFenced as exc:
                assert "GPU reservation" in str(exc)
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(claim, requests * 2))
        assert results.count(None) == 2 and len(set(results)) == 2
        (key, auth), (later, other) = sorted(requests, key=lambda row: row[0] not in results)
        assert store.get(later)["pod_uid"] is None
        assert grants.grant(store, grants.prepared(store, "independent"), grants.evidence(grants.OTHER))["accepted"]
        pod = deepcopy(args[7]["items"][0])
        pod["metadata"]["uid"] = auth["pod_uid"]
        partial = deepcopy(pod)
        partial["spec"]["containers"].pop()
        partial["status"]["containerStatuses"].pop(0)
        assert partial["spec"]["containers"][0]["name"] == partial["status"]["containerStatuses"][0]["name"]
        assert not store.observe_pod(key, partial)
    with closing(AttemptStore(tmp_path)) as recovered:
        with pytest.raises(AttemptConflict):
            recovered.mark_reclaimed(key)
        assert recovered.observe_pod(key, pod)
        with pytest.raises(AttemptFenced, match="GPU reservation"):
            recovered.start_worker(later, **other, evidence=data)
        assert recovered.mark_reclaimed(key)["state"] == "failed"
        assert recovered.start_worker(later, **other, evidence=data)["attempt_id"] == later
