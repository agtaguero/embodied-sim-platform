"""Reject mismatched trusted input selections before admitting a preflight Job."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.app import native_routing
from local_platform.cluster_execution.native_adapter import prepare_native
from local_platform.evaluation_protocols import get_protocol
from local_platform.libero_execution.contract import PROTOCOL_ID as LIBERO
from local_platform.simpler_execution.contract import MATCHING, PROTOCOL_ID as BRIDGE


def preflight(source, adapter, checkpoint=None):
    topology = {"adapter": adapter, "checkpoint_id": checkpoint} if adapter else "single-worker"
    profile = SimpleNamespace(image="worker", sha256="profile", source_artifact=None, policy={"topology": topology})
    routes = {source + "." + checkpoint: "selected"} if checkpoint else {}
    configuration = SimpleNamespace(routes=routes, immutable_input_identity=lambda _: {"verified": True})
    checks = Mock()
    checks.completed_with_another_name.return_value = None
    checks.select.return_value = ({"status": "QUEUED"}, None)
    checks.receipt.return_value = {"status": "QUEUED"}
    qualifications = Mock()
    qualifications.binding.return_value = {"revision": "registered"}
    cluster = SimpleNamespace(profile_for_model=Mock(return_value=profile), profile_for=Mock(return_value=profile),
                              executor=SimpleNamespace(configuration=configuration), native_checks=checks,
                              model_qualifications=qualifications, native_routing=native_routing)
    svc = SimpleNamespace(source=source, manager=SimpleNamespace(models=None))

    def admit(protocol, streams, model=None):
        request = {"plan_id": "frozen", **({"model_id": model} if model else {})}
        return prepare_native(cluster, svc, {"plan": {"protocol": {"id": protocol}}},
                              {"streams": streams}, request, deferred=True)

    return cluster, admit


@pytest.mark.parametrize("model", ["octo-small", "octo-base"])
def test_simpler_bridge_does_not_start_a_paired_matching_preflight(model):
    cluster, admit = preflight("simpler_native", "octo-simpler", model)
    with pytest.raises(ValueError, match="Bridge"):
        admit(BRIDGE, [], model)
    assert not cluster.native_checks.mock_calls
    assert admit(MATCHING, [], model) == {"status": "QUEUED"}
    cluster.native_checks.select.assert_called_once()


def test_simpler_reference_route_and_matching_use_distinct_model_selection():
    cluster, admit = preflight("simpler_native", None)
    with pytest.raises(ValueError, match="Visual Matching"):
        admit(MATCHING, [])
    assert not cluster.native_checks.mock_calls
    assert admit(BRIDGE, []) == {"status": "QUEUED"}
    cluster.native_checks.select.assert_called_once()


def libero_streams():
    rows = get_protocol(LIBERO)["configurations"]
    return [{"task_ids": [r["task_id"] for r in rows[start:start + 10]]} for start in range(0, 40, 10)]


@pytest.mark.parametrize("adapter", ["groot17-libero10", "oft-libero10"])
def test_libero10_pair_rejects_other_tasks_even_in_an_additional_stream(adapter):
    cluster, admit = preflight("libero_native", adapter)
    spatial, objects, goal, ten = libero_streams()
    for invalid in ([spatial], [ten, objects], [goal, ten], [{"suite": "libero_10", **spatial}]):
        with pytest.raises(ValueError, match="LIBERO-10"):
            admit(LIBERO, invalid, "model")
    assert not cluster.native_checks.mock_calls
    cluster.model_qualifications.binding.assert_not_called()
    assert admit(LIBERO, [ten], "model") == {"status": "QUEUED"}
    cluster.model_qualifications.binding.assert_called_once()
    cluster.native_checks.select.assert_called_once()


def test_pi05_pair_keeps_all_four_default_suites():
    cluster, admit = preflight("libero_native", "pi05-libero")
    assert admit(LIBERO, libero_streams(), "model") == {"status": "QUEUED"}
    cluster.native_checks.select.assert_called_once()
