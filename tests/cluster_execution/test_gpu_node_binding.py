"""Offline checks for calibration identity and the resulting Kubernetes scheduling constraints."""

from copy import deepcopy
import re
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.gpu_placement import apply_gpu_node_binding, gpu_node_digest
from local_platform.cluster_execution.profile_v2 import PREFERRED, REQUIRED
from scripts.dev.configure_cluster_pools import eligible_for
from tests.cluster_execution import test_gpu_pair_preflight as preflight


candidate = preflight.candidate


@pytest.fixture
def node(candidate):
    node = candidate[0]
    node["metadata"]["name"] = "gpu-1.example"
    return node


def test_digest_ignores_transient_state_and_equivalent_quantities(node):
    digest = gpu_node_digest(node)
    assert re.fullmatch("[0-9a-f]{64}", digest)
    node["metadata"].update(resourceVersion="2", annotations={"heartbeat": "new"})
    node["metadata"]["labels"].update({"nvidia.com/gfd.timestamp": "1234", "team": "blue"})
    node["status"]["conditions"][0].update(lastHeartbeatTime="later", status="False")
    node["status"]["allocatable"].update({
        "cpu": "6", "memory": "24576Mi", "ephemeral-storage": "8192Mi", "pods": "110000m",
        "nvidia.com/gpu.shared": "1",
    })
    assert gpu_node_digest(node) == digest
    del node["status"]["allocatable"]["ephemeral-storage"]
    without_storage = gpu_node_digest(node)
    node["status"]["allocatable"]["ephemeral-storage"] = "0"
    assert gpu_node_digest(node) == without_storage != digest


@pytest.mark.parametrize("section,key,value", [
    ("metadata", "name", "gpu-2.example"), ("metadata", "uid", "replacement"),
    ("allocatable", "cpu", "5999m"), ("allocatable", "memory", "23Gi"),
    ("allocatable", "ephemeral-storage", "7Gi"), ("allocatable", "pods", "109"),
    ("labels", "execution.sim-platform.io/gpu-sharing", "exclusive"), ("labels", "nvidia.com/gpu.product", "other"),
    ("labels", "nvidia.com/gpu.count", "2"), ("labels", "nvidia.com/gpu.memory", "24575"),
    ("labels", "nvidia.com/gpu.replicas", "1"), ("labels", "nvidia.com/gpu.sharing-strategy", "none"),
    ("labels", "nvidia.com/mig.strategy", "mixed"),
])
def test_digest_binds_node_inventory_and_budget(node, section, key, value):
    digest = gpu_node_digest(node)
    sections = {"metadata": node["metadata"], "labels": node["metadata"]["labels"],
                "allocatable": node["status"]["allocatable"]}
    sections[section][key] = value
    assert gpu_node_digest(node) != digest


@pytest.mark.parametrize("key", ["nvidia.com/cuda.driver-version.full", "nvidia.com/cuda.driver.major",
                                 "nvidia.com/cuda.driver-version.revision", "nvidia.com/driver.version"])
def test_reported_driver_change_or_missing_label_invalidates_previous_binding(node, key):
    missing = gpu_node_digest(node)
    node["metadata"]["labels"][key] = "580"
    previous = gpu_node_digest(node)
    node["metadata"]["labels"][key] = "590"
    assert len({missing, previous, gpu_node_digest(node)}) == 3


@pytest.mark.parametrize("key,value", [("uid", ""), ("uid", " "), ("uid", None), ("name", "bad_node"),
                                      ("cpu", None), ("memory", "4Zi"), ("pods", "1.5"), ("pods", None)])
def test_digest_rejects_unusable_identity_or_budget(node, key, value):
    section = node["metadata"] if key in {"name", "uid"} else node["status"]["allocatable"]
    if value is None:
        del section[key]
    else:
        section[key] = value
    with pytest.raises(ValueError):
        gpu_node_digest(node)


def name_rule(name, operator="In"):
    return {"key": "metadata.name", "operator": operator, "values": [name]}


def test_multiple_node_names_use_individual_terms_and_are_stable_on_reapplication():
    long_name = "a" * 63 + ".example"
    bindings = {"z": "a" * 64, long_name: "b" * 64}
    pod = {}
    apply_gpu_node_binding(pod, bindings)
    terms = [{"matchFields": [name_rule(name)]} for name in (long_name, "z")]
    expected = {"affinity": {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": terms}}}}
    assert pod == expected
    apply_gpu_node_binding(pod, bindings)
    assert pod == expected


def test_binding_intersects_each_alternative_without_changing_shared_profile():
    zones = [{"key": "zone", "operator": "In", "values": ["east", "west"]}]
    terms = [
        {"matchFields": [name_rule("removed")]},
        {"matchFields": [name_rule("a"), name_rule("a", "NotIn")]},
        {"matchFields": [name_rule("a", "NotIn")], "matchExpressions": zones},
        {"matchExpressions": [{"key": "zone", "operator": "In", "values": ["south"]}]},
    ]
    preferred = [{"weight": 2, "preference": {"matchExpressions": zones}}]
    profile = {
        "nodeSelector": {"pool": "gpu"},
        "tolerations": [{"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"}],
        "affinity": {"nodeAffinity": {PREFERRED: preferred, REQUIRED: {"nodeSelectorTerms": terms}},
                     "podAntiAffinity": {PREFERRED: []}},
    }
    frozen = deepcopy(profile)
    pod = dict(profile)
    bindings = {"a": "a" * 64, "b": "b" * 64}
    apply_gpu_node_binding(pod, bindings)
    assert profile == frozen
    actual = deepcopy(pod)
    actual["affinity"]["nodeAffinity"][REQUIRED] = frozen["affinity"]["nodeAffinity"][REQUIRED]
    assert actual == frozen
    for name in ("a", "b", "removed", "new"):
        for zone in ("east", "west", "south", "north"):
            node = {"metadata": {"name": name, "labels": {"zone": zone, "pool": "gpu"}}}
            before = eligible_for(node, SimpleNamespace(policy={"placement": profile}, gpu_class=None))
            after = eligible_for(node, SimpleNamespace(policy={"placement": pod}, gpu_class=None))
            assert after == (before and name in bindings)


@pytest.mark.parametrize("bindings", [
    {}, None, [], {"valid": "a" * 63}, {"valid": "A" * 64}, {"valid": 1}, {"valid": "x" * 64},
    {"bad..name": "a" * 64}, {"-bad": "a" * 64}, {"a" * 64: "a" * 64}, {("a" * 63 + ".") * 3 + "b" * 62: "a" * 64},
])
def test_malformed_binding_cannot_modify_the_pod(bindings):
    pod = {}
    with pytest.raises(ValueError):
        apply_gpu_node_binding(pod, bindings)
    assert pod == {}


@pytest.mark.parametrize("terms", [
    [], [{}], [{"matchFields": [name_rule("elsewhere")]}], [{"matchFields": [name_rule("a", "NotIn")]}],
    [{"matchFields": [name_rule("a", "Exists")]}], [{"matchFields": [{**name_rule("a"), "key": "metadata.uid"}]}],
    [{"matchFields": [{**name_rule("a"), "values": ["a", "b"]}]}],
    [{"matchFields": [{**name_rule("a", "NotIn"), "values": ["a", "b"]}]}],
    [{"matchFields": [name_rule("a")]}, {"matchExpressions": [{"key": "zone", "operator": "In", "values": []}]}],
])
def test_empty_intersection_or_malformed_terms_cannot_widen_required_affinity(terms):
    pod = {"affinity": {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": terms}}}}
    original = deepcopy(pod)
    with pytest.raises(ValueError):
        apply_gpu_node_binding(pod, {"a": "a" * 64})
    assert pod == original


@pytest.mark.parametrize("pod", [
    {"nodeName": "elsewhere"}, {"affinity": None}, {"affinity": {"nodeAffinity": []}},
    {"affinity": {"nodeAffinity": {REQUIRED: {}}}},
])
def test_preassigned_or_malformed_pod_cannot_bypass_binding(pod):
    with pytest.raises(ValueError):
        apply_gpu_node_binding(pod, {"a": "a" * 64})
