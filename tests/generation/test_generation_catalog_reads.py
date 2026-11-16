"""Registrations declare catalog identity reads; the catalog holds no provider list."""
import importlib
from pathlib import Path

import pytest

from local_platform.generation import catalog_reads
from local_platform.generation.catalog_reads import CatalogReads, validate
from local_platform.generation.provider_registry import registration

ROOT = Path(__file__).resolve().parents[2]
PROVIDERS = sorted(path.stem for path in (ROOT / "local_platform/generation/providers").glob("*.json"))


def _references(declaration):
    steps = [step for group in declaration.get("groups", []) for step in group["steps"]]
    steps += [declaration["robots"]] if "robots" in declaration else []
    for step in steps:
        if "read" in step:
            yield step["read"]
        yield from (token[len("callable:"):] for token in step.get("arguments", []) if token.startswith("callable:"))


@pytest.mark.parametrize("provider", PROVIDERS)
def test_every_registration_declares_resolvable_reads(provider):
    declaration = validate(registration(provider)["catalog"])
    assert declaration.get("groups"), provider
    for reference in _references(declaration):
        module, _, name = reference.partition(":")
        assert callable(getattr(importlib.import_module("local_platform." + module), name)), reference


def test_catalog_source_names_no_provider():
    source = (ROOT / "local_platform/generation/catalog.py").read_text()
    for pattern in ('recipe["provider"] ==', 'recipe["provider"] in', 'recipe.get("provider") in'):
        assert pattern not in source


@pytest.mark.parametrize("declaration", [
    [], {"unknown": 1}, {"evidence": "other"}, {"groups": "steps"},
    {"groups": [{"steps": []}]},
    {"groups": [{"steps": [{"field": "x", "read": "os.path:join"}]}]},
    {"groups": [{"steps": [{"field": "x", "read": "generation.catalog:../escape"}]}]},
    {"groups": [{"steps": [{"field": "x", "read": "generation.catalog:runtime_root", "arguments": ["request.body"]}]}]},
    {"groups": [{"steps": [{"field": "x", "read": "generation.catalog:runtime_root", "arguments": ["callable:os:system"]}]}]},
    {"groups": [{"steps": [{"field": "X-bad", "read": "generation.catalog:runtime_root"}]}]},
    {"groups": [{"steps": [{"read": "generation.catalog:runtime_root"}]}]},
    {"groups": [{"steps": [{"field": "x", "merge": True, "read": "generation.catalog:runtime_root"}]}]},
    {"groups": [{"steps": [{"field": "x", "read": "generation.catalog:runtime_root", "fresh": "yes"}]}]},
    {"groups": [{"steps": [{"require_versions": [], "message": "m"}]}]},
    {"groups": [{"error": 1, "steps": [{"field": "x", "read": "generation.catalog:runtime_root"}]}]},
])
def test_malformed_declarations_are_rejected(declaration):
    with pytest.raises(ValueError):
        validate(declaration)


def test_groups_stop_at_their_first_failure_and_later_failures_replace_the_reason(monkeypatch):
    calls = []

    def ok(*arguments, fresh=False):
        calls.append(("ok", arguments, fresh))
        return {"value": list(arguments)}

    def fail(*arguments, fresh=False):
        calls.append(("fail", arguments, fresh))
        raise ValueError("missing input")
    module = type("Module", (), {"ok": staticmethod(ok), "fail": staticmethod(fail)})
    monkeypatch.setattr(catalog_reads, "_function", lambda reference: getattr(module, reference.partition(":")[2]))
    declaration = validate({"groups": [
        {"steps": [{"field": "a", "read": "generation.x:ok", "arguments": ["runtime_root", "recipe.task_id"], "fresh": True},
                   {"field": "b", "read": "generation.x:fail"},
                   {"field": "c", "read": "generation.x:ok"}]},
        {"error": "second: ", "steps": [{"field": "d", "read": "generation.x:fail"}]},
        {"requires_runtime": True, "steps": [{"field": "e", "read": "generation.x:ok"}]},
        {"steps": [{"require_versions": ["mimicgen"], "message": "no mimicgen"}]},
    ]})
    execution = {"versions": {}}
    reason = CatalogReads("/runtime").apply(declaration, {"task_id": "t"}, execution, {"available": False})
    assert reason == "no mimicgen"
    assert execution == {"versions": {}, "a": {"value": ["/runtime", "t"]}}
    assert [name for name, *_ in calls] == ["ok", "fail", "fail"]
    assert calls[0][2] is True
    execution = {"versions": {"mimicgen": "1"}}
    assert CatalogReads("/runtime").apply(declaration, {"task_id": "t"}, execution, {"available": True}) == "second: missing input"
    assert execution["e"] == {"value": []}


def test_shared_failures_are_reused_only_within_one_request(monkeypatch):
    calls = []

    def flaky(path):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("changed while reading")
        return {"path": path}
    module = type("Module", (), {"flaky": staticmethod(flaky)})
    monkeypatch.setattr(catalog_reads, "_function", lambda reference: module.flaky)
    declaration = {"groups": [{"steps": [{"field": "x", "read": "generation.x:flaky",
                                          "arguments": ["execution.path"], "shared": True}]}]}
    request = CatalogReads("/runtime")
    assert request.apply(declaration, {}, {"path": "p"}, {"available": True}) == "changed while reading"
    assert request.apply(declaration, {}, {"path": "p"}, {"available": True}) == "changed while reading"
    execution = {"path": "p"}
    assert CatalogReads("/runtime").apply(declaration, {}, execution, {"available": True}) == ""
    assert execution["x"] == {"path": "p"} and calls == ["p", "p"]
