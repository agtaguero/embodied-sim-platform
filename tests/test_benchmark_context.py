"""Frozen experiment declarations; fixtures never qualify engines or models."""
from copy import deepcopy
import json
import importlib

import numpy as np

import pytest
from fastapi import HTTPException

from local_platform.benchmark_context import benchmark_context, comparison_context, training_provenance
from local_platform.evaluation_comparison import EvaluationComparisonService
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_execution.service import ProtocolExecutionService
from test_robocasa_execution_service import service as robocasa_service
from test_robotwin_execution_service import service as robotwin_service
from test_robocasa_model_registry import service as robocasa_registry
from test_robotwin_model_registry import service as robotwin_registry


@pytest.mark.parametrize("fixture,benchmark,track", [
    ("robotwin_service", "robotwin", "cotrain_unspecified"),
    ("robocasa_service", "robocasa", "multitask_pretraining"),
])
def test_context_is_frozen_returned_and_used_by_comparison(request, fixture, benchmark, track):
    service = request.getfixturevalue(fixture)
    ProtocolExecutionService(service.manager, service.plans)
    preview = service.preview(service.test.payload)["benchmark_context"]
    first = service.create(service.test.payload)
    second = service.create({**service.test.payload, "capture": False})
    stored = service._load(first["id"])
    context = first["benchmark_context"]
    assert context == preview == stored["benchmark_context"]
    assert context["training"]["track"] == track
    assert context["model_identity_sha256"] == service.test.binding["identity_sha256"]
    assert context["comparability"]["official_score_available"] is False
    assert context["comparability"]["official_track_qualified"] is False
    assert service.list()["items"][0]["benchmark_context"] == context
    report = EvaluationComparisonService(service.store).compare([first["id"], second["id"]])
    assert report["executions"][0]["benchmark_context"] == context
    assert all(reason in report["executions"][0]["condition_issues"]
               for reason in context["comparability"]["reasons"])
    # Merely relabeling a model must not turn equivalent experiment conditions
    # into different rollout conditions; model identities remain in summaries.
    alternate = benchmark_context(service.plans.get(first["plan_id"], full=True)["plan"],
                                  {**service.test.binding, "model_id": "another-model", "identity_sha256": "a" * 64})
    assert comparison_context(alternate) == comparison_context(context)


@pytest.mark.parametrize("fixture,benchmark", [("robotwin_service", "robotwin"), ("robocasa_service", "robocasa")])
def test_legacy_absence_is_not_backfilled_and_false_claim_is_rejected(request, fixture, benchmark):
    service = request.getfixturevalue(fixture)
    ProtocolExecutionService(service.manager, service.plans)
    first, second = service.create(service.test.payload), service.create(service.test.payload)
    table = benchmark + "_executions"
    value = service._load(first["id"])
    value.pop("benchmark_context")

    def write(document):
        with service.store.lock, service.store.db:
            service.store.db.execute(f"UPDATE {table} SET document=?,sha256=? WHERE id=?",
                                     (json.dumps(document), digest(document), first["id"]))

    write(value)
    before = service.store.db.execute(f"SELECT document,sha256 FROM {table} WHERE id=?", (first["id"],)).fetchone()
    assert service.get(first["id"])["benchmark_context"] is None
    assert EvaluationComparisonService(service.store).compare([first["id"], second["id"]])["executions"][0]["benchmark_context"] is None
    after = service.store.db.execute(f"SELECT document,sha256 FROM {table} WHERE id=?", (first["id"],)).fetchone()
    assert tuple(before) == tuple(after)
    value["benchmark_context"] = deepcopy(first["benchmark_context"])
    value["benchmark_context"]["comparability"]["official_track_qualified"] = True
    body = {k: v for k, v in value["benchmark_context"].items() if k != "sha256"}
    value["benchmark_context"]["sha256"] = digest(body)
    write(value)
    with pytest.raises((HTTPException, ValueError)):
        service.get(first["id"])
    with pytest.raises((HTTPException, ValueError)):
        EvaluationComparisonService(service.store).compare([first["id"], second["id"]])


def test_target_remains_runnable_as_pretraining_transfer_without_finetune_claim(robocasa_service):
    service = robocasa_service
    protocol = get_protocol("robocasa-target50-target.v2")
    plan = service.plans.create({"name": "Target transfer fixture", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": ["NavigateKitchen"], "overrides": {"episodes": 1}}})
    preview = service.preview({**service.test.payload, "plan_id": plan["id"]})
    assert preview["ready"] is True
    context = service.create({**service.test.payload, "plan_id": plan["id"]})["benchmark_context"]
    assert context["evaluation"] == {"role": "pretraining_only_transfer", "splits": ["target"]}
    assert context["training"]["task_group"] is None and context["training"]["data_fraction"] is None
    assert context["comparability"]["official_track_qualified"] is False


@pytest.mark.parametrize("fixture,benchmark", [("robotwin_registry", "robotwin"), ("robocasa_registry", "robocasa")])
def test_registry_public_training_declaration_and_new_records(request, fixture, benchmark):
    registry = request.getfixturevalue(fixture)
    expected = training_provenance(benchmark)
    assert registry.catalog()["training_provenance"] == expected
    created = registry.submit()
    assert created["training"] == expected
    before = deepcopy(registry._owned(created["id"]))
    assert registry.model(created["id"])["training_provenance"] == expected
    assert registry._owned(created["id"]) == before


@pytest.mark.parametrize("fixture,benchmark,width", [("robotwin_registry", "robotwin", 14),
                                                     ("robocasa_registry", "robocasa", 12)])
def test_qualification_rechecks_all_actions_despite_finite_claim(request, fixture, benchmark, width):
    registry = request.getfixturevalue(fixture)
    module = importlib.import_module(f"local_platform.{benchmark}_execution.model_registry")
    model = registry.submit()
    registry.execute(model["id"])
    folder = registry._folder(model["id"])
    report = module.bounded_json(folder / f"{benchmark}-forward.json")
    observation = module.bounded_json(folder / f"{benchmark}-observation.json")
    chunk = np.zeros((50, width), dtype="<f4")
    chunk[-1, 0] = np.nan
    from local_platform.robotwin_execution.policy import _pack_action_chunk
    report["actions"] = _pack_action_chunk(chunk)
    report["forward"]["actions_sha256"] = module.policy._digest(chunk.tobytes())
    assert report["finite"] is True
    with pytest.raises(ValueError, match="fully finite"):
        module._verify_forward(report, registry.test.binding, observation)
