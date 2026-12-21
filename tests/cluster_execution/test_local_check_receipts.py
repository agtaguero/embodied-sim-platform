"""Reconcile actual cache-check receipts with a pinned local inventory and sealed candidates."""

from copy import deepcopy
import json

import pytest

from scripts.dev import build_staged_image as staged, review_local_image_retention as audit
from tests.cluster_execution import test_local_image_retention as local


@pytest.fixture
def records(tmp_path, monkeypatch):
    def git(root, *args):
        assert args[:2] == ("show", "-s") and args[-1] == local.COMMIT
        return {"--format=%cs": "2026-12-20", "--format=%ct": "1797764136"}[args[2]]

    monkeypatch.setattr(staged.build, "git", git)
    inputs = dict(role="control", source_commit=local.COMMIT, dockerfile="Dockerfile",
                  dockerfile_sha256="d" * 64, offline_materials=dict(platform="linux/amd64", run_network="none"))
    normal = dict(inputs, local_tag=staged.expected_tag(tmp_path, inputs), local_id=local.NORMAL,
                  schema="sim-platform-image-receipt.v1", manifest_digest=local.MANIFEST,
                  local_oci=audit.candidates.store.MARKER)
    state, coverage = local.reports()
    image = coverage["images"].pop(local.BUILD)
    coverage["images"][normal["local_tag"]] = image
    rows = {"build": normal}
    for mode in ("cold", "warm"):
        cold = mode == "cold"
        name = "repeat17-control"
        check = dict(namespace=name, layers_disabled=cold, source_date_epoch=1797764136, build_seconds=3.125)
        rows[mode] = dict(inputs, local_tag=staged.expected_tag(tmp_path, inputs, name, cold),
                          local_id=local.CHECK, schema="sim-platform-local-image.v1", build_check=check)
    state, _ = local.reports({r["local_tag"]: r["local_id"] for r in rows.values()})
    coverage["docker"] = local.store.coverage(coverage["images"], state["objects"])

    def pins():
        pairs = {k: local.write(tmp_path / k, r) for k, r in rows.items()}
        image["receipt_sha256"] = pairs["build"][1]
        return list(pairs.values())

    return state, coverage, rows, pins


def test_both_inputs_are_checked_without_reading_layers(records, tmp_path, capsys):
    state, coverage, rows, pins = records
    files = pins()
    args = ["--inventory", *local.write(tmp_path / "state", state),
            "--coverage", *local.write(tmp_path / "coverage", coverage)]
    for pair in reversed(files):
        args.extend(["--pair-receipt", *pair])
    assert audit.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    checks = result["pair_receipts"]
    assert checks["checks"] == 2 and checks["matching_builds"] == 1 and not checks["legacy_config_only"]
    assert set(checks["digests"]) == {row["local_tag"] for row in rows.values()}
    assert result["check_receipts_verified"] and result["verification"] == "metadata-only"
    assert result["simulation"]["check_tags"] == 2
    assert not result["deletion_authorized"] and not result["external_references_checked"]
    assert audit.review(state, coverage, receipts=files, keep=[local.CHECK])["simulation"]["check_tags"] == 0


def test_short_tag_match_alone_does_not_establish_full_input_equality(records, monkeypatch):
    state, coverage, rows, pins = records
    expected = staged.expected_tag
    original = rows["warm"]["dockerfile_sha256"]

    def same_label(root, inputs, *args):
        return expected(root, dict(inputs, dockerfile_sha256=original), *args)

    monkeypatch.setattr(staged, "expected_tag", same_label)
    rows["warm"]["dockerfile_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="full input hashes"):
        audit.review(state, coverage, receipts=pins())


def test_configuration_id_in_legacy_manifest_field_is_never_a_distribution_receipt(records):
    state, coverage, rows, pins = records
    for key in ("cold", "warm"):
        rows[key].update(schema="sim-platform-image-receipt.v1", manifest_digest=local.CHECK)
    result = audit.review(state, coverage, receipts=pins())
    assert result["pair_receipts"]["legacy_config_only"] == 2
    assert result["simulation"]["check_tags"] == 0
    assert "legacy-config-only" in result["roles"]["control"]["pairs"][0]["held_by"]


def test_unmatched_tests_can_be_accounted_for_but_stay_held(records):
    state, coverage, rows, pins = records
    files = pins()
    image = coverage["images"].pop(rows["build"]["local_tag"])
    coverage["images"][local.BUILD] = image
    coverage["docker"] = local.store.coverage(coverage["images"], state["objects"])
    result = audit.review(state, coverage, receipts=files[1:])
    assert result["pair_receipts"]["matching_builds"] == 0
    assert not result["simulation"]["check_tags"]


@pytest.mark.parametrize("fault", ["missing", "duplicate", "changed", "ordinary", "manifest", "configuration",
                                    "epoch", "commit", "role", "namespace", "cold", "bool", "marker",
                                    "inputs", "seconds", "legacy", "build-inputs", "unexpected-field"])
def test_changed_or_incomplete_receipts_never_produce_an_estimate(records, fault):
    state, coverage, rows, pins = records
    cold = rows["cold"]
    check = cold["build_check"]
    if fault == "manifest":
        rows["build"]["manifest_digest"] = local.NORMAL
    elif fault == "configuration":
        cold["local_id"] = local.NORMAL
    elif fault == "epoch":
        check["source_date_epoch"] += 1
    elif fault == "commit":
        cold["source_commit"] = local.COMMIT[:12] + "0" * 28
    elif fault == "role":
        cold["role"] = "web"
    elif fault == "namespace":
        check["namespace"] = "other-check"
    elif fault == "cold":
        check["layers_disabled"] = False
    elif fault == "bool":
        check["layers_disabled"] = 1
    elif fault == "seconds":
        check["build_seconds"] = float("inf")
    elif fault == "unexpected-field":
        check["extra"] = True
    elif fault == "marker":
        cold["base_images_checked"] = False
    elif fault == "inputs":
        rows["warm"]["dockerfile_sha256"] = "1" * 64
    elif fault == "legacy":
        cold.update(schema="sim-platform-image-receipt.v1", manifest_digest=local.MANIFEST)
    elif fault == "build-inputs":
        rows["build"]["dockerfile"] = "other/Dockerfile"
    files = pins()
    if fault == "missing":
        files.pop()
    elif fault == "duplicate":
        files.append(deepcopy(files[0]))
    elif fault == "changed":
        files[1] = [files[1][0], "1" * 64]
    elif fault == "ordinary":
        coverage["images"][rows["build"]["local_tag"]]["receipt_sha256"] = "e" * 64
    with pytest.raises(ValueError):
        audit.review(state, coverage, receipts=files)
