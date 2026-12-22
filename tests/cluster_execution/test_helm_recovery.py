"""Restore only the images and Helm settings belonging to an accepted slot."""
from hashlib import sha256
import json
import sys

import pytest

from scripts.dev import manage_release_images, release_helm, release_inventory as inv, release_site


AUX = "0/workbench/sidecar"
CONTROL = "sha256:" + "1" * 64
WORKER = "sha256:" + "2" * 64


@pytest.fixture
def offline(tmp_path, monkeypatch, capsys):
    state = inv.advance(None, {"revision": "r2", "images": {
        "control": "build/api@" + CONTROL, "worker-data": "build/worker@" + WORKER,
    }}, "none", {"control": {}, "worker-data": {}})
    inv.write(tmp_path / "releases.json", state)
    monkeypatch.setattr(release_helm.subprocess, "check_output", lambda *a, **kw: pytest.fail("called Helm"))

    def export(consumer, kind):
        monkeypatch.setattr(sys, "argv", ["release", "bootstrap", str(tmp_path / "releases.json"),
                                          "--slot", "current", "--consumer", consumer, "--format", kind])
        try:
            manage_release_images.main()
        except SystemExit as exc:
            output = capsys.readouterr()
            assert exc.code == 2 and output.out == "" and "Cannot read" in output.err
            assert "private-placeholder" not in output.err
            return None
        return capsys.readouterr().out

    return export


def settings():
    worker = release_site.pin("formal", "worker-data", WORKER)
    return {"images": {"control": release_site.pin("formal", "control", CONTROL)},
            "clusterConfiguration": {"profiles": [{"id": "cpu", "image": worker}]},
            "extra": "private-placeholder"}


def snapshot(version, values):
    manifest = "# private-placeholder\n"
    row = release_helm.describe(version, values)
    row["recovery"] = {"settingsValues": {k: v for k, v in values.items() if k not in release_helm.FIELDS},
                       "manifest": manifest, "manifestSha256": sha256(manifest.encode()).hexdigest(),
                       "valuesSha256": sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()}
    return row


def accepted(values):
    return {"revision": "r2", "primaryHelm": snapshot(2, values),
            "imageBindingsDigest": release_site.bindings_digest("r2", release_site.image_overlay(values)),
            "helmValuesSha256": release_site.settings_digest(values)}


@pytest.mark.parametrize("kind", ["values", "manifest", "bindings"])
@pytest.mark.parametrize("consumer", ["primary", AUX])
def test_foreign_archive_with_same_revision_cannot_be_exported(offline, tmp_path, kind, consumer):
    value = settings()
    value["clusterConfiguration"]["profiles"][0]["image"] = release_site.pin("formal", "worker-data", CONTROL)
    inv.write(tmp_path / "observed-r2.json", accepted(value))
    inv.write(tmp_path / "helm-r2.json", {AUX: snapshot(11, value)})
    assert offline(consumer, kind) is None


@pytest.mark.parametrize("fault", ["settings", "overlay", "role", "bindings", "paired", "staging", "auxiliary", "workload"])
def test_primary_recovery_checks_observation_and_nested_consumers(offline, tmp_path, fault):
    value = settings()
    worker = value["clusterConfiguration"]["profiles"][0]["image"]
    foreign = release_site.pin("formal", "worker-data", "sha256:" + "4" * 64)
    if fault == "role":
        value["images"]["control"] = worker
    if fault == "bindings":
        value["releaseImageBindings"] = {"images/control": worker}
    if fault == "paired":
        value["clusterConfiguration"]["profiles"][0]["topology"] = {"policy_image": foreign}
    if fault == "staging":
        value["clusterConfiguration"]["input_staging_images"] = {"cpu": foreign}
    if fault == "auxiliary":
        value["releaseHelmValues"] = {AUX: {"images": {"control": foreign}, "clusterConfiguration": {"profiles": []}}}
    if fault == "workload":
        value["releaseWorkloadImages"] = {"aux": foreign}
    observed = accepted(value)
    if fault == "settings":
        observed["helmValuesSha256"] = "a" * 64
    if fault == "overlay":
        observed["imageBindingsDigest"] = "sha256:" + "a" * 64
    inv.write(tmp_path / "observed-r2.json", observed)
    assert offline("primary", "values") is None


def test_secondary_variant_does_not_replace_the_primary_control(offline, tmp_path):
    state = inv.read(tmp_path / "releases.json")
    state["current"]["images"]["control/test"] = {"source": "build/other@" + WORKER, "tag": "r2-test"}
    inv.write(tmp_path / "releases.json", state)
    value = settings()
    value["images"]["control"] = release_site.pin("formal", "control", WORKER)
    inv.write(tmp_path / "observed-r2.json", accepted(value))
    assert offline("primary", "bindings") is None


def test_accepted_legacy_binding_keeps_the_original_source_repository(offline, tmp_path):
    values = settings()
    values["images"]["control"] = "old/build/api@" + CONTROL
    observed = accepted(values)
    row = {"key": "control", "legacy": values["images"]["control"],
           "canonical": release_site.pin("formal", "control", CONTROL)}
    observed["legacyBindings"] = {"images/control": row}
    inv.write(tmp_path / "observed-r2.json", observed)
    assert json.loads(offline("primary", "values")) == values
    row["canonical"] = release_site.pin("formal", "control", WORKER)
    inv.write(tmp_path / "observed-r2.json", observed)
    assert offline("primary", "bindings") is None


@pytest.mark.parametrize("fault", ["revision", "aux-version", "aux-settings", "selection"])
def test_auxiliary_revision_is_independent_but_must_match_readback(offline, tmp_path, fault):
    values = settings()
    primary = settings()
    primary["releaseHelmValues"] = {AUX: {k: values[k] for k in release_helm.FIELDS}}
    observed = accepted(primary)
    auxiliary = snapshot(19, values)
    observed["auxiliaryHelm"] = {AUX: {"revision": 19, "settings": auxiliary["settings"]}}
    inv.write(tmp_path / "observed-r2.json", observed)
    inv.write(tmp_path / "helm-r2.json", {AUX: auxiliary})
    assert json.loads(offline(AUX, "values")) == values
    if fault == "revision":
        observed["revision"] = "r3"
    if fault == "aux-version":
        observed["auxiliaryHelm"][AUX]["revision"] = 17
    if fault == "aux-settings":
        observed["auxiliaryHelm"][AUX]["settings"] = "c" * 64
    if fault == "selection":
        primary = settings()
        primary["clusterConfiguration"]["profiles"][0]["id"] = "different"
        observed.update(accepted(dict(settings(), releaseHelmValues={AUX: {k: primary[k] for k in release_helm.FIELDS}})))
    inv.write(tmp_path / "observed-r2.json", observed)
    assert offline(AUX, "manifest") is None
