"""Prove that a simulation-only staging result cannot promote an incomplete upstream install."""

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from scripts.dev import check_robocasa_inputs as check, native_candidate_context as shared, robocasa_recipe as candidate


def read(name):
    return (candidate.build.ROOT / name).read_bytes()


@pytest.mark.parametrize("fault", [
    "", "profile", "transitive", "solver", "extra", "source", "missing", "partial", "added", "changed", "no-conflict",
])
def test_accepts_exact_simulation_scope_only(fault):
    report = dict(role="bench-robocasa", python="3.11", target="linux/amd64",
                  simulation_profile=dict(profile="robocasa", passed=True, failures=[], verified_wheel_metadata=1),
                  solver_extra_checked=True, source_checkouts_checked=True, present_payloads_checked=True,
                  missing_sha256={}, unresolved={}, unverified_extras={}, base_dependency_conflicts=[],
                  extra_dependency_conflicts=[], source_products_unlocked=[], present={"example": "one"}, wheel_pins=1,
                  editable_conflicts=[["robocasa", "tianshou", "==0.4.10", None], ["robocasa", "lerobot", "==0.3.3", None]])
    if not fault:
        candidate.require_simulation(report)
        return
    if fault == "profile":
        report["simulation_profile"]["passed"] = False
    elif fault == "transitive":
        report["base_dependency_conflicts"].append(["other"])
    elif fault == "solver":
        report["solver_extra_checked"] = False
    elif fault == "extra":
        report["unverified_extras"]["etils"] = ["epy"]
    elif fault == "source":
        report["source_checkouts_checked"] = False
    elif fault == "missing":
        report["missing_sha256"]["absent"] = ["example"]
    elif fault == "partial":
        report["wheel_pins"] = 2
    elif fault == "added":
        report["editable_conflicts"].append(["robosuite", "other", "", None])
    elif fault == "changed":
        report["editable_conflicts"][0][2] = "==1"
    else:
        report["editable_conflicts"].clear()
    with pytest.raises(ValueError, match="dependency closure"):
        candidate.require_simulation(report)


@pytest.mark.parametrize("fault", ["", "role", "worker", "base", "abi", "system", "wheel", "entry", "editable"])
def test_stage_cannot_use_replay_or_legacy_environment(fault):
    spec = json.loads(read(candidate.LOCK))
    if not fault:
        locked = candidate.recipe(read)
        assert locked["sources"] == [] and locked["runtimes"] == [spec["runtime"]]
        assert candidate.build.recipe_lock(candidate.build.ROOT / "config/runtime-specs/robocasa/image.json",
                                          spec["runtime"]["lock"]) == read(candidate.updates.WHEEL_INPUTS[spec["role"]][0])
        registered = json.loads(read(json.loads(read(candidate.updates.CATALOG))[spec["role"]]["materials"]))
        assert registered["runtimes"] == locked["runtimes"]
        assert registered["sources"] == candidate.evaluation_sources.selection(read, spec["role"])
        return
    if fault == "role":
        spec["role"] = "replay-robocasa"
    elif fault == "worker":
        spec["runtime"]["python"] = "/usr/bin/python3"
    elif fault == "base":
        spec["base_image"] = spec["runtime_python_image"]
    elif fault == "abi":
        spec["runtime"]["version"] = "3.10"
    elif fault == "system":
        spec["system_packages"]["lock_sha256"] = "1" * 64
    elif fault == "wheel":
        spec["runtime"]["lock"] = spec["runtime"]["lock"].replace("evaluation", "replay")
    elif fault == "entry":
        spec["entrypoint"][-1] = "local_platform.robocasa_execution.paired"
    else:
        spec["runtime"]["editable_sources"] = []
    with pytest.raises(ValueError):
        candidate.recipe(lambda name: json.dumps(spec).encode() if name == candidate.LOCK else read(name))


@pytest.mark.parametrize("fault", ["", "renamed", "assets", "receipt", "link", "existing"])
def test_context_includes_only_verified_worktrees_and_fork(tmp_path, monkeypatch, fault):
    root = tmp_path / "sources"
    output = tmp_path / "native-materials"
    dest = output / "sources"
    dest.mkdir(parents=True)
    commits = {name: chr(97 + i) * 40 for i, name in enumerate(candidate.TREES)}
    for name in (*commits, candidate.FORK, "robocasa-openpi"):
        (root / name).mkdir(parents=True)
    original = root / candidate.FORK / "installation.json"
    original.write_bytes(b"original")
    report = {"source": {"revisions": commits}, "policy_source": {"receipt_sha256": sha256(b"original").hexdigest()}}
    monkeypatch.setattr(candidate.build, "git", lambda path, *_: commits[path.name])
    if fault == "renamed":
        commits["elsewhere"] = commits.pop(candidate.TREES[0])
    elif fault == "assets":
        (root / candidate.TREES[1] / "robosuite/models/assets").mkdir(parents=True)
    elif fault == "receipt":
        original.write_bytes(b"changed")
    elif fault == "link":
        original.rename(tmp_path / "other")
        original.symlink_to(tmp_path / "other")
    elif fault == "existing":
        (dest / "stale").touch()
    if fault:
        with pytest.raises(ValueError):
            candidate.attach_sources(tmp_path, output, report)
        assert all((root / name).is_dir() for name in candidate.TREES)
        return
    entries = candidate.attach_sources(tmp_path, output, report)
    assert {e["destination"]: e["commit"] for e in entries} == commits
    assert {p.name for p in dest.iterdir()} == {*candidate.TREES, candidate.FORK}
    assert (dest / candidate.FORK / original.name).read_bytes() == b"original"


def test_context_cli_preserves_upstream_diagnostics_and_cleans_scratch(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(check.updates, "revision", lambda *_: "a" * 40)
    monkeypatch.setattr(check, "MaterialCatalog", lambda _, __, scratch: SimpleNamespace(scratch=scratch))
    report = dict(missing_sha256={}, base_dependency_conflicts=[], extra_dependency_conflicts=[],
                  unverified_extras=[], editable_conflicts=[["robocasa", "tianshou", "==0.4.10", None]])
    monkeypatch.setattr(check, "review", lambda *_: dict(report))

    def stage(store, read, result, commit, reserve, receipt, limit):
        assert reserve == 5 and receipt == ["bases", "hash"] and limit == 777 and store.scratch.is_dir()
        calls.append(store.scratch)
        return {"built": False, "enrolled": False}

    monkeypatch.setattr(candidate, "stage", stage)
    args = ["--material-catalog", "catalog", "--catalog-sha256", "pin", "--fork-repack-sha256", "repack",
            "--source-receipt", "proof", "digest", "--min-free-bytes", "5", "--scratch-root", str(tmp_path)]
    assert check.main(args) == 1 and not calls
    assert "simulation_context" not in json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit):
        check.main(args + ["--check-simulation-context", "bases", "hash"])
    assert check.main(args + ["--check-simulation-context", "bases", "hash", "--max-base-tar-bytes", "777"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["editable_conflicts"] == report["editable_conflicts"]
    assert not data["simulation_context"]["built"] and len(calls) == 1 and not calls[0].exists()


@pytest.mark.parametrize("limit,same_store", [(0, True), (1, False), (1234, True)])
def test_both_archives_must_be_in_the_same_store_and_checked_with_a_limit(tmp_path, monkeypatch, limit, same_store):
    calls = []
    spec = candidate.recipe(read)
    store = SimpleNamespace(root=tmp_path)
    catalog = SimpleNamespace(root=tmp_path if same_store else tmp_path / "other")
    refs = [spec["base_image"], spec["runtime_python_image"]]
    inputs = {"known_bases": {ref: i for i, ref in enumerate(refs)}}
    monkeypatch.setattr(shared.offline_oci, "open_inputs", lambda *_: (inputs, catalog))
    monkeypatch.setattr(shared.offline_oci, "inspect_base",
                        lambda root, ref, row, **kw: calls.append((root, ref, row, kw)))
    receipt = ("inputs.json", "pin")
    if not same_store or not limit:
        with pytest.raises(ValueError, match="offline library"):
            shared.archive_bases(store, spec, receipt, limit)
        assert not calls
        return
    shared.archive_bases(store, spec, receipt, limit)
    assert calls == [(tmp_path, ref, i, {"max_tar_bytes": limit}) for i, ref in enumerate(refs)]


def test_room_for_archive_but_not_all_locked_packages_never_starts_staging(tmp_path, monkeypatch):
    spec = candidate.recipe(read)
    store = SimpleNamespace(checksum="catalog", scratch=tmp_path, wheels={})
    report = dict(catalog_sha256="catalog", wheel_lock_sha256=spec["runtimes"][0]["lock_sha256"], present={})
    monkeypatch.setattr(candidate, "require_simulation", lambda _: None)
    monkeypatch.setattr(shared, "archive_bases", lambda *_: {})
    monkeypatch.setattr(shared.shutil, "disk_usage", lambda _: SimpleNamespace(free=1024))
    with pytest.raises(ValueError, match="Insufficient room"):
        candidate.stage(store, read, report, "head", 1024, ("inputs.json", "pin"), 1234)
    assert not (tmp_path / "context").exists()
