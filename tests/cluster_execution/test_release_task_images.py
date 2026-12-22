"""Only queued work and attempts still awaiting cleanup hold a worker's old release pins."""

from contextlib import closing
from dataclasses import replace
import json

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterExecutor, ClusterProfile
from scripts.dev import check_release_task_images as check
from . import test_maniskill_pair_recovery as recovery, test_profile_v2 as profiles


rig, pairs, api_db = recovery.rig, recovery.pairs, recovery.api_db
STAGING = "formal.invalid/sim-platform/worker-data@sha256:" + "d" * 64


@pytest.mark.parametrize("role", ["single", "policy", "simulator"])
def test_queue_and_frozen_job_pins(rig, role):
    if role == "single":
        doc = profiles.cpu_profile(rig.profile)
    elif role == "policy":
        doc = profiles.maniskill_profile_document(rig, "maniskill-rgb-sac", "rgb-sac")
    else:
        doc = profiles.simpler_profile_document(rig, "octo-small")
    profile = ClusterProfile.from_dict(doc)
    prefix = (profile.image, True, profile.snapshot(), profile.sha256)
    workers = [profile.image]
    if role != "single":
        workers.append(doc["topology"][role + "_image"])
    queued = (*prefix, False, True, [], [])
    assert check.images([queued]) == sorted(workers)
    job = (*prefix, True, True, workers, [STAGING])
    assert check.images([queued, job]) == sorted([*workers, STAGING])
    with pytest.raises(ValueError, match="profile"):
        check.images([job, (STAGING, *queued[1:])])
    for bad in [
        (False, workers, [STAGING]),
        (True, workers, []),
        (True, [STAGING], [STAGING]),
        (True, workers, ["formal.invalid/unpinned:latest"]),
    ]:
        with pytest.raises(ValueError, match="Invalid frozen"):
            check.images([queued, (*prefix, True, *bad)])


def test_legacy_request_requires_pinned_primary():
    pin = "registry.invalid/sim-platform/bench@sha256:" + "a" * 64
    row = (pin, False, None, "b" * 64, False, True, [], [])
    assert check.images([row]) == [pin]
    with pytest.raises(ValueError, match="task image"):
        check.images([row, (None, *row[1:])])


def test_api_role_reads_queue_then_job_and_releases_only_after_cleanup(pairs, api_db, tmp_path, monkeypatch, capsys):
    profile = pairs.config.profiles["maniskill-ppo"]
    config = replace(pairs.config, input_staging_images={profile.id: STAGING})
    workers = [profile.image, profile.policy["topology"]["policy_image"]]

    def readback():
        check.main()
        return json.loads(capsys.readouterr().out)

    with closing(AttemptStore.from_environment(tmp_path)) as store:
        store.db.execute(
            "UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'", ([profile.sha256],)
        )
        executor = ClusterExecutor(store, pairs.client, config)
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
        monkeypatch.delenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE")
        request = executor.frozen_request(handler="service.native", profile_id=profile.id, payload=pairs.payload)
        store.accept_task("native", "private-run", "private-key", request)
        assert readback() == sorted(workers)
        attempt = store.prepare_queued(config.namespace)
        key = attempt["attempt_id"]
        store.freeze_manifest(key, executor._manifest(attempt))
        assert not pairs.kube.objects["jobs"]
        assert readback() == sorted([*workers, STAGING])
        store.mark_reclaimed(key, failed_reason="stopped before dispatch")
        assert readback() == sorted([*workers, STAGING])
        store.mark_objects_cleaned(key)
        assert readback() == []
