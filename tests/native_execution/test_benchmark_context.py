"""Frozen experiment declarations; fixtures never qualify engines or models."""
from copy import deepcopy
import importlib

import numpy as np

import pytest

from local_platform.benchmarks.context import training_provenance


@pytest.mark.parametrize("fixture,benchmark", [("robotwin_model_registry_service", "robotwin"), ("robocasa_model_registry_service", "robocasa")])
def test_registry_public_training_declaration_and_new_records(request, fixture, benchmark):
    registry = request.getfixturevalue(fixture)
    expected = training_provenance(benchmark)
    assert registry.catalog()["training_provenance"] == expected
    created = registry.submit()
    assert created["training"] == expected
    before = deepcopy(registry._owned(created["id"]))
    assert registry.model(created["id"])["training_provenance"] == expected
    assert registry._owned(created["id"]) == before


@pytest.mark.parametrize("fixture,benchmark,width", [("robotwin_model_registry_service", "robotwin", 14),
                                                     ("robocasa_model_registry_service", "robocasa", 12)])
def test_qualification_rechecks_all_actions_despite_finite_claim(request, fixture, benchmark, width):
    registry = request.getfixturevalue(fixture)
    module = importlib.import_module(f"local_platform.{benchmark}_execution.model_registry")
    model = registry.submit()
    registry.execute(model["id"])
    folder = registry._folder(model["id"])
    report = module.bounded_json(folder / f"{benchmark}-forward.json")
    observation = module.bounded_json(folder / f"{benchmark}-observation.json")
    chunk = np.zeros((50, width), dtype="<f8" if benchmark == "robocasa" else "<f4")
    chunk[-1, 0] = np.nan
    report["actions"] = chunk.tolist()  # The report's own format; NaN only as an in-memory claim.
    report["forward"]["actions_sha256"] = module.policy._digest(chunk.tobytes())
    assert report["finite"] is True
    with pytest.raises(ValueError, match="fully finite"):
        module._verify_forward(report, registry.test.binding, observation)
