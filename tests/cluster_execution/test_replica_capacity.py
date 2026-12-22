"""Exercise scratch limits with synthetic fixed inputs, frozen envelopes and rendered Jobs."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from local_platform.cluster_execution import ClusterConfiguration, ClusterProfile
from local_platform.cluster_execution.artifact_store import bundles
from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE
from local_platform.cluster_execution.artifact_store.storage import MIB
from local_platform.cluster_execution.models import validate_envelope
from tests.cluster_execution import test_gpu_pair_observations as records
from tests.cluster_execution import test_paired_model_qualification as pairs
from tests.cluster_execution.test_paired_gpu_dispatch import shared

rig, candidate, pair_run, objects = pairs.rig, pairs.candidate, pairs.pair_run, pairs.objects


def replica_config(pair_run, objects, family="robocasa", expanded=24_662_037_938, scratch=8192):
    records.select_pair(pair_run, "pi05-" + family)
    profile = shared(pair_run[2])
    profile["resources"]["ephemeral_storage_mib"] = scratch
    profile["source_artifact"].update(objects.stage({ARCHIVE: b"scene"}), expanded_bytes=expanded)
    profile["model_artifact"] = objects.stage({"binding.json": b"{}"})
    key = profile["id"]
    return dict(schema="sim-platform-cluster.v1", namespace="tests", callback_url="https://api/internal/v1",
                profiles=[profile], volumes=[], artifact_backend="s3", model_input_claims={key: "weights"},
                evaluation_input_replicas={key: {"claim": "scenes", "model": "2" * 64, "source": "3" * 64}})


@pytest.mark.parametrize(("family", "expanded", "scratch"), [
    ("robocasa", 24_662_037_938, 8192), ("robotwin", 5_417_001_889, 4096), ("robodojo", 40 * 1024**3, 8192),
])
def test_complete_replicas_use_their_own_capacity_through_job_freeze(rig, pair_run, objects, family, expanded, scratch):
    config = ClusterConfiguration.from_dict(replica_config(pair_run, objects, family, expanded, scratch))
    profile, = config.profiles.values()
    executor = rig.executor
    executor.configuration, executor.artifacts = config, objects
    payload = bundles.freeze_inputs(objects, {}, {}, storage_mib=scratch)
    request = executor.frozen_request(handler="service.native", payload=payload, profile_id=profile.id)
    assert request["payload"]["source_inputs"]["expanded_bytes"] == expanded
    attempt = rig.store.create(scope="tests", run_id="big-inputs", namespace=config.namespace, request=request)
    assert validate_envelope(attempt["envelope"])
    job = executor._manifest(attempt)
    spec = job["spec"]["template"]["spec"]
    volumes = {v["name"]: v for v in spec["volumes"]}
    assert volumes["execution-inputs"]["emptyDir"]["sizeLimit"] == f"{scratch}Mi"
    for area, claim in (("model", "weights"), ("source", "scenes")):
        assert volumes["published-" + area]["persistentVolumeClaim"]["claimName"] == claim
    init, = spec["initContainers"]
    seals, = [json.loads(row["value"]) for row in init["env"] if row["name"] == "SIM_PLATFORM_EVALUATION_INPUT_SEALS"]
    assert seals == {"model": "2" * 64, "source": "3" * 64}
    assert "execution.sim-platform.io/volume-inputs" in job["metadata"]["annotations"]
    # A queued attempt cannot lose its required volume and then stage into a smaller scratch allocation.
    larger = replace(profile, resources=replace(profile.resources, ephemeral_storage_mib=65536))
    executor.configuration = replace(config, profiles={profile.id: larger}, evaluation_input_replicas={})
    with pytest.raises(ValueError, match="source.*storage"):
        executor._manifest(attempt)
    rig.store.freeze_manifest(attempt["attempt_id"], job)
    assert executor._manifest(attempt) == job


def test_replica_does_not_exempt_an_incomplete_or_unsealed_profile(pair_run, objects):
    doc = replica_config(pair_run, objects, expanded=8192 * MIB)
    row, = doc["profiles"]
    key = row["id"]
    ClusterConfiguration.from_dict(doc)
    for changes in ({"evaluation_input_replicas": {}}, {"evaluation_input_replicas": {}, "model_input_claims": {}},
                    {"model_input_claims": {}}, {"evaluation_input_replicas": {key: {"model": "2" * 64}}}):
        with pytest.raises(ValueError, match="source.*storage|seal every|read-only model"):
            ClusterConfiguration.from_dict({**doc, **changes})
    plain = deepcopy(doc)
    plain["evaluation_input_replicas"] = {}
    plain["profiles"][0]["source_artifact"]["expanded_bytes"] -= 1
    config = ClusterConfiguration.from_dict(plain)
    # Expansion alone fits, but the archive and the bundle together do not.
    profile = config.profiles[key]
    payload = bundles.freeze_inputs(objects, {}, {}, storage_mib=8192)
    with pytest.raises(ValueError, match="expanded sources"):
        bundles.validate_bundle(objects, payload, 8192, profile.model_artifact, profile.source_artifact)


@pytest.mark.parametrize("expanded", [False, 0, -1, 1.25, "100", 2**63])
def test_frozen_source_byte_count_remains_bounded(pair_run, objects, expanded):
    row, = replica_config(pair_run, objects, expanded=expanded)["profiles"]
    with pytest.raises(ValueError, match="bounded registered layout"):
        ClusterProfile.from_dict(row, frozen_snapshot=True)
