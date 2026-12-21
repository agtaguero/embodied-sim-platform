"""Offline rehearsal path and one-image limit for the held RoboCasa simulation role."""

from argparse import Namespace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import build_robocasa_candidate as candidate


SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
TAG = "sim-platform-build/bench-robocasa:build-20261221-gaaaaaaaaaaaa-222222222222"
LIMITS = dict(max_ids=5, max_tags=5, max_logical_bytes=600, max_role_builds=2, max_role_checks=0, reserve_bytes=20)
SAMPLE = dict(cache_upper_bytes=20, builder="default", same_filesystem=False, engine_free_bytes=200,
              scratch_free_bytes=200, image_rows=1, image_rows_sha256="image-set")
STATE = dict(ids=0, tags=0, logical_bytes=0, objects={}, roles={}, engine_ids=["other"], docker_free_bytes=200)
BUDGET = Namespace(peak_bytes=100, scratch_free_bytes=20, cache_only=130)


def inputs():
    references = {"PYTHON_IMAGE": "docker.io/library/python@" + DIGEST,
                  "NATIVE_PYTHON_IMAGE": "docker.io/library/python@sha256:" + "c" * 64}
    bindings = {}
    for ref in references.values():
        manifest = ref.split("@")[1]
        bindings[ref] = dict(source=ref, manifest=manifest, config=DIGEST, diff_ids=[DIGEST],
                             local_tag=candidate.docker.local_tag(manifest))
    return dict(bindings=bindings, inputs_sha256="f" * 64), references


@pytest.mark.parametrize("tag", [None, TAG])
def test_build_command_never_routes_to_a_remote_or_creates_unrequested_tags(tmp_path, tag):
    bindings, refs = inputs()
    cmd = candidate.command(tmp_path, "default", bindings, refs, SHA, tag)
    assert cmd[:3] == ["docker", "buildx", "build"]
    assert {"--pull=false", "--network=none", "SIM_BUILD_OFFLINE=1", "SOURCE_COMMIT=" + SHA} <= set(cmd)
    assert not {"--pull", "--push", "--ssh", "--secret"} & set(cmd)
    assert cmd[cmd.index("--target") + 1] == "robocasa-bench" and cmd.count("--build-context") == 2
    assert cmd[-1] == str(tmp_path / "context")
    assert all("docker.io" not in arg for arg in cmd)
    for name, ref in refs.items():
        alias = "127.0.0.1:0/sim-platform-source@" + ref.split("@")[1]
        assert name + "=" + alias in cmd
        assert alias + "=docker-image://" + bindings["bindings"][ref]["local_tag"] in cmd
    if tag:
        assert cmd.count("--load") == cmd.count("--tag") == 1 and cmd[cmd.index("--tag") + 1] == tag
        assert "--output=type=cacheonly" not in cmd
    else:
        assert {"--load", "--tag"}.isdisjoint(cmd) and cmd.count("--output=type=cacheonly") == 1
    bindings["bindings"][refs["PYTHON_IMAGE"]]["local_tag"] = "docker.io/example:untrusted"
    with pytest.raises(ValueError):
        candidate.command(tmp_path, "default", bindings, refs, SHA, tag)


@pytest.mark.parametrize("change", [
    {"cache_upper_bytes": 31}, {"scratch_free_bytes": 119}, {"engine_free_bytes": 119},
    {"same_filesystem": True}, {"image_rows_sha256": "different"}, {"builder": "other"},
])
def test_capacity_or_builder_drift_holds_both_modes(change):
    for tag in (TAG, None):
        with pytest.raises(ValueError, match="held"):
            candidate.check_space(BUDGET, LIMITS, dict(SAMPLE, **change), STATE, tag, SAMPLE)


def test_even_a_different_existing_test_image_uses_the_only_load_slot():
    occupied = dict(STATE, roles={candidate.ROLE: {"build": 1}})
    with pytest.raises(ValueError, match="already exists"):
        candidate.check_space(BUDGET, LIMITS, SAMPLE, occupied, TAG)
    candidate.check_space(BUDGET, LIMITS, SAMPLE, occupied, None)
    candidate.check_space(BUDGET, LIMITS, SAMPLE, STATE, TAG)
    with pytest.raises(ValueError, match="max_tags"):
        candidate.check_space(BUDGET, dict(LIMITS, max_tags=0), SAMPLE, STATE, TAG)


@pytest.mark.parametrize("fault", ["", "extra", "alias", "parent", "role", "cache", "occupied", "capacity"])
def test_loaded_image_and_budget_are_rechecked(fault):
    image = dict(tags=[TAG], expected_metadata=True, other_aliases=0, container=False, revision=SHA, size=90)
    after = dict(SAMPLE, image_rows=2, image_rows_sha256="new")
    final = dict(STATE, ids=1, tags=1, logical_bytes=90, engine_ids=["other", DIGEST], objects={DIGEST: image})
    if not fault:
        candidate.readback(SAMPLE, after, STATE, final, BUDGET, LIMITS, SHA, TAG, DIGEST)
        return
    if fault == "extra":
        after["image_rows"] += 1
    elif fault == "alias":
        image["other_aliases"] = 1
    elif fault == "parent":
        final["engine_ids"].remove("other")
    elif fault == "role":
        image["tags"] = ["other"]
    elif fault == "cache":
        after["cache_upper_bytes"] += 101
    elif fault == "occupied":
        image["container"] = True
    else:
        after["engine_free_bytes"] = 19
    with pytest.raises(ValueError):
        candidate.readback(SAMPLE, after, STATE, final, BUDGET, LIMITS, SHA, TAG, DIGEST)


def test_cache_solve_cannot_silently_load_an_image():
    with pytest.raises(ValueError, match="cache solve"):
        candidate.readback(SAMPLE, dict(SAMPLE, image_rows=2), STATE, STATE, BUDGET, LIMITS, SHA, None, None)


def pin(root, name, data):
    path = root / name
    path.write_text(json.dumps(data))
    return path, sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("action", ["cache", "load", "preexisting", "build-error", "changed-review", "changed-head"])
def test_candidate_build_writes_a_separate_nonpromotable_receipt_only_after_readback(tmp_path, monkeypatch, action):
    destination = tmp_path / "receipt" if action != "cache" else None
    context = dict(schema="sim-platform-robocasa-simulation-context.v1")
    review = dict(source_commit=SHA, role=candidate.ROLE, simulation_context=context)
    options = Namespace(**vars(BUDGET), scratch_directory=tmp_path, max_base_tar_bytes=1024,
                        review=pin(tmp_path, "review.json", review), load_candidate=destination,
                        limits=pin(tmp_path, "limits.json", LIMITS))
    if action == "changed-review":
        options.review[0].write_text("{}")
    if action == "preexisting":
        destination.mkdir()
    calls = []

    def git(_, op, *args):
        if op == "rev-parse":
            return "b" * 40 if action == "changed-head" else SHA
        return "2026-12-21" if op == "show" else ""

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert (destination / "request.json").is_file()
        assert not (destination / "verified.json").exists()
        if action == "build-error":
            raise OSError("injected")
        Path(cmd[cmd.index("--metadata-file") + 1]).write_text(json.dumps({"containerimage.digest": DIGEST}))

    def state():
        if not calls or not destination:
            return STATE
        tag = calls[0][calls[0].index("--tag") + 1]
        image = dict(tags=[tag], size=88, revision=SHA, expected_metadata=True, container=False, other_aliases=0)
        return dict(STATE, ids=1, tags=1, logical_bytes=88, objects={DIGEST: image}, engine_ids=["other", DIGEST])

    monkeypatch.setattr(candidate.build, "git", git)
    monkeypatch.setattr(candidate.offline_staging, "builder", lambda *_, **kw: None)
    monkeypatch.setattr(candidate.docker, "current_builder", lambda: "default")
    monkeypatch.setattr(candidate.build, "offline_builder", lambda *_, **kw: None)
    monkeypatch.setattr(candidate, "prepare", lambda *_: inputs())
    monkeypatch.setattr(candidate.inventory, "snapshot", state)
    monkeypatch.setattr(candidate.inventory, "cache_snapshot",
                        lambda _: dict(SAMPLE, image_rows=1 + int(bool(calls and destination))))
    monkeypatch.setattr(candidate.docker, "matches", lambda *_: True)
    monkeypatch.setattr(candidate.docker, "inspect_local", lambda _: None)
    monkeypatch.setattr(candidate.docker, "check_build", lambda *_: None)
    monkeypatch.setattr(candidate.subprocess, "run", run)
    monkeypatch.setattr(candidate.build, "_cache_build", lambda cmd, *_: calls.append(cmd) or {"seconds": 2})
    if action in ("changed-head", "changed-review", "preexisting"):
        with pytest.raises(ValueError):
            candidate.solve(options, 3, tmp_path)
        assert not calls
    elif action == "build-error":
        with pytest.raises(OSError, match="injected"):
            candidate.solve(options, 3, tmp_path)
        assert (destination / "request.json").exists() and not (destination / "verified.json").exists()
    else:
        result = candidate.solve(options, 3, tmp_path)
        assert result["release_eligible"] is False and result["loaded"] == (action == "load")
        assert len(calls) == 1
        if destination:
            assert json.loads((destination / "verified.json").read_bytes()) == result
            assert result["local_id"] == DIGEST
        else:
            assert "local_id" not in result and result["local_tag"] is None
