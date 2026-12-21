"""Check portable OpenPI inputs with synthetic files. Never start an evaluator or a policy."""
import json
from pathlib import Path
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from local_platform.installation_paths import NATIVE_BINDING_PATHS, PROJECT_ROOT, installation_fields
from local_platform.models.cluster_qualification import _runtime_settings
from local_platform.native import allocated_resources
from local_platform.robocasa_execution import paired_qualification as casa
from local_platform.robocasa_serial import worker as casa_worker
from local_platform.robotwin_execution import paired_qualification as twin
from local_platform.robotwin_serial import worker as twin_worker


@pytest.fixture(params=[twin, casa], ids=["robotwin", "robocasa"])
def pair(request, tmp_path, monkeypatch):
    adapter = request.param
    family = "robotwin" if adapter is twin else "robocasa"
    root = tmp_path / "model"
    model = root / "checkpoint"
    model.mkdir(parents=True)
    (model / "installation.json").write_text('{"files":[{"path":"weights"}]}')
    (model / "weights").write_bytes(b"synthetic")
    tokenizer = root / "tokenizer"
    tokenizer.write_bytes(b"example")
    rpc = Mock(return_value="1" * 64)
    ctx = NS(runtime_root=PROJECT_ROOT, model_mount={"mount_root": str(root)}, environment={}, report=Mock(),
             output=tmp_path / "out", deadline=time.monotonic() + 100, simulator=NS(rpc=NS(call=rpc)),
             envelope={"deadline_seconds": 100, "profile_snapshot": {"topology": {"policy_image": "policy"}},
                       "payload": {"source_inputs": {}}})
    # Produce the same portable representation as the two official preparation commands.
    binding = {"python": str(PROJECT_ROOT / ".env/bin/python"), "source_root": str(PROJECT_ROOT / "policy-source"),
               "model_root": str(model), "tokenizer_path": str(tokenizer), "checkpoint_manifest_sha256": "2" * 64,
               "python_executable_sha256": "1" * 64, "schema": family + "-pi05-binding.v1"}
    if adapter is twin:
        checkpoint = model / twin.policy.CHECKPOINT_PREFIX
        checkpoint.mkdir(parents=True)
        binding["checkpoint_root"] = str(checkpoint)
    else:
        binding.update(profile=casa.registry.PROFILE, source_revision=casa.policy.SOURCE_REVISION,
                       checkpoint_revision=casa.policy.CHECKPOINT_REVISION, config=casa.policy.MODEL_CONFIG,
                       use_quantile_norm=False)
        spec = tmp_path / "spec"
        spec.mkdir()
        (spec / "checkpoint.json").write_text('{"files":[{"path":"weights"}]}')
        monkeypatch.setattr(casa.policy, "SPECIFICATION", spec)
    saved = installation_fields(binding, NATIVE_BINDING_PATHS, portable=True)
    path = root / "binding.json"
    path.write_text(json.dumps(saved))
    settings = _runtime_settings({"binding_path": "$model/binding.json", "model_python": ".env/bin/python",
                                  "native_python": "native/python", "native_source": "simulator"}, ctx)
    expected = adapter.policy.binding_identity(binding)

    def capture(context, argv, directory, *_):
        for flag in ("--output", "--report"):
            Path(argv[argv.index(flag) + 1]).write_text(json.dumps({"observation_sha256": "3" * 64,
                                                                  "seed": 0, "task_id": "synthetic"}))

    def call(method, *args):
        if method == "interpreter_sha256":
            return binding["python_executable_sha256"]
        assert method == "qualify"
        return {"forward": {"actions_sha256": "4" * 64}, "shape": [50, 14 if adapter is twin else 12],
                "identity_sha256": expected}

    def forward(report, real, observation):
        assert adapter.policy.binding_identity(real) == report["identity_sha256"]

    rpc.side_effect = call
    monkeypatch.setattr(adapter, "capture", Mock(side_effect=capture))
    monkeypatch.setattr(adapter.registry, "_verify_forward", forward)
    monkeypatch.setattr(adapter.registry, "verify_observation" if adapter is twin else "_verify_native", Mock())
    monkeypatch.setattr(adapter.registry if adapter is twin else adapter,
                        "_runtime_identity" if adapter is twin else "runtime_identity", Mock())
    return NS(adapter=adapter, path=path, saved=saved, expected=expected, binding=binding, model=model,
              worker=twin_worker if adapter is twin else casa_worker, context=ctx, settings=settings)


@pytest.mark.parametrize("portable", [True, False])
def test_qualification_reads_the_bound_subdirectory_and_keeps_original_bytes(pair, portable):
    if not portable:
        pair.path.write_text(json.dumps(pair.binding))
    raw = pair.path.read_bytes()
    model, record, files = pair.adapter.qualify({"model_id": "a" * 16}, pair.context, pair.settings)
    assert record["binding"] == pair.binding
    assert record["identity_sha256"] == model["identity_sha256"] == pair.expected
    assert {pair.path, pair.model / "installation.json", pair.model / "weights"} <= set(map(Path, files))
    assert pair.path.read_bytes() == raw


@pytest.mark.parametrize("field", ["python", "model_root", "tokenizer_path", "source_root", "escape"])
def test_bad_binding_stops_before_observation(pair, field):
    if field == "escape":
        field = "checkpoint_root" if pair.adapter is twin else "tokenizer_path"
        pair.saved[field] = str(pair.path.parent / ".." / "outside")
    else:
        pair.saved[field] = str(pair.path.parents[1] / "outside")
    pair.path.write_text(json.dumps(pair.saved))
    with pytest.raises(ValueError):
        pair.adapter.qualify({"model_id": "a" * 16}, pair.context, pair.settings)
    pair.adapter.capture.assert_not_called()


@pytest.mark.parametrize("case", ["missing_mount", "tokenizer_link", "wrong_directory"])
def test_binding_checks_before_policy_or_probe(pair, case):
    if case == "missing_mount":
        pair.context.model_mount = None
    elif case == "tokenizer_link":
        alias = pair.path.parent / "alias"
        alias.symlink_to("tokenizer")
        pair.saved["tokenizer_path"] = str(alias)
    elif pair.adapter is twin:
        pair.saved["checkpoint_root"] = str(pair.model)
    else:
        pair.saved["model_root"] = pair.saved["tokenizer_path"]
    pair.path.write_text(json.dumps(pair.saved))
    with pytest.raises(ValueError):
        pair.adapter.qualify({"model_id": "a" * 16}, pair.context, pair.settings)
    pair.context.simulator.rpc.call.assert_not_called()
    pair.adapter.capture.assert_not_called()


def test_serial_worker_rechecks_the_same_absolute_identity(pair, tmp_path, monkeypatch):
    monkeypatch.setattr(allocated_resources, "configure_worker", Mock())
    encoder = tmp_path / "encoder"
    encoder.write_bytes(b"synthetic")
    request = {"model_binding_path": str(pair.path), "model_identity": pair.expected,
               "ffmpeg": {"path": str(encoder), "identity": {}}}
    # Only the next, deliberately failed encoder check should stop this worker.
    with pytest.raises(ValueError, match="video encoder changed"):
        pair.worker.run(request, tmp_path, ())
    pair.path.write_text(json.dumps(dict(pair.saved, python="other/python")))
    with pytest.raises(ValueError, match="model binding changed"):
        pair.worker.run(request, tmp_path, ())
