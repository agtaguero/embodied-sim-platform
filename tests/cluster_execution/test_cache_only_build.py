"""A cache-only solve can check the Dockerfile but never seal or publish an image."""

import json
from pathlib import Path
import subprocess

import pytest

from scripts.dev import build_staged_image as single, local_build_inventory as inv
from . import test_cpu_pilot_review as initial, test_local_build_budget as budget


batch, stage, pilot = initial.batch, initial.stage, initial.pilot
request_case = budget.request_case


@pytest.mark.parametrize("size,expected", [
    ("0B", 0), ("125B", 125), ("4.096kB", 4097), ("150MB", 151_000_000),
    ("160.6GB", 160_700_000_000), ("10.07GB", 10_080_000_000), ("1.001TB", 1_002_000_000_000),
])
def test_rounded_cache_totals_include_shared_layers(size, expected):
    assert inv._cache_bytes(["Private: 0B", "Reclaimable: 123MB", "Total:\t\t" + size]) == expected


@pytest.mark.parametrize("lines", [
    [], ["Private: 10GB"], ["Total: 20B", "Total: 0B"], ["Total: 0.1B"], ["Total: -4MB"],
    ["Total: 100MiB"], ["Total: 2,5GB"], ["Total: 10GB*"], ["Total: unknown"],
])
def test_an_ambiguous_cache_inventory_never_counts_as_zero(lines):
    with pytest.raises(ValueError):
        inv._cache_bytes(lines)


def test_all_engine_images_include_dangling_ids_but_names_stay_private(monkeypatch, tmp_path):
    rows = [budget.IDENT + "|private/site|existing", budget.OTHER + "|<none>|<none>"]

    def fake(*argv):
        if argv[0] == "info":
            return [str(tmp_path)]
        if argv[:2] == ("image", "ls"):
            assert "-a" in argv and "--no-trunc" in argv
            return rows
        assert argv == ("buildx", "du", "--builder", "local")
        return ["Shared: 12GB", "Private: 2GB", "Total: 14GB"]

    monkeypatch.setattr(inv, "docker", fake)
    monkeypatch.setattr(single.docker, "current_builder", lambda: "local")
    first = inv.cache_snapshot(tmp_path)
    assert first["image_rows"] == 2 and first["same_filesystem"]
    assert "private/site" not in json.dumps(first) and first["cache_upper_bytes"] == 15_000_000_000
    rows.reverse()
    assert inv.cache_snapshot(tmp_path)["image_rows_sha256"] == first["image_rows_sha256"]
    rows[0] = budget.IDENT + "|<none>|<none>"
    assert inv.cache_snapshot(tmp_path)["image_rows_sha256"] != first["image_rows_sha256"]
    for invalid in ([], ["short|build|tag"]):
        rows[:] = invalid
        with pytest.raises(ValueError):
            inv.cache_snapshot(tmp_path)


def sample(**values):
    return {**dict(builder="synthetic", cache_upper_bytes=30, image_rows=6, image_rows_sha256="a" * 64,
                   engine_free_bytes=30, scratch_free_bytes=30, same_filesystem=False), **values}


@pytest.mark.parametrize("change,reason", [
    ({"cache_upper_bytes": 31}, "cache-limit"), ({"engine_free_bytes": 29}, "engine-reserve"),
    ({"scratch_free_bytes": 29}, "scratch-reserve"), ({"same_filesystem": True}, "engine-reserve"),
    ({"tags": 0}, "max_tags"), ({"size": 9}, "max_logical_bytes"),
])
def test_before_build_preserves_a_separate_material_and_engine_peak(request_case, monkeypatch, change, reason):
    root, options, _, _ = request_case
    options.cache_only = 50
    limits = dict(budget.LIMITS, max_tags=change.get("tags", 1), max_logical_bytes=change.get("size", 10))
    options.limits = budget.write(root / "limits", limits)
    monkeypatch.setattr(single.build, "offline_builder", lambda *a, **k: None)
    monkeypatch.setattr(single.docker, "current_builder", lambda: "synthetic")
    monkeypatch.setattr(inv, "cache_snapshot", lambda _: sample(**change))
    monkeypatch.setattr(single.build, "main", lambda *a, **k: pytest.fail("Budget exceeded"))
    report = single.run(root, options)
    assert report["decision"] == "hold" and reason in report["blockers"] and not report["cache_verified"]
    assert "after" not in report


@pytest.mark.parametrize("options", [
    {"cache_check": "trial"}, {"cold": True}, {"existing": ("a", "b")}, {"build": "receipt"},
    {"cache_only": -1}, {"cache_only": True}, {"scratch_free_bytes": None}, {"peak_bytes": 0},
])
def test_only_the_single_locked_mode_can_rehearse(request_case, options):
    root, request, _, _ = request_case
    request.cache_only = 50
    with pytest.raises(ValueError):
        single.run_locked(root, request, snapshot=budget.inventory({}))
    vars(request).update(options)
    with pytest.raises(ValueError):
        single.run(root, request)


@pytest.mark.parametrize("after,reason", [
    (dict(image_rows_sha256="b" * 64), "engine-images-changed"), (dict(image_rows=7), "engine-images-changed"),
    (dict(cache_upper_bytes=51), "cache-growth"), (dict(engine_free_bytes=9), "engine-reserve"),
    (dict(builder="switched"), "builder-changed"), (dict(scratch_free_bytes=9), "scratch-reserve"),
])
def test_post_build_drift_never_passes(request_case, monkeypatch, after, reason):
    root, options, _, _ = request_case
    options.cache_only = 50
    monkeypatch.setattr(single.build, "offline_builder", lambda *a, **k: None)
    monkeypatch.setattr(single.docker, "current_builder", lambda: "synthetic")
    snapshots = iter([sample(), sample(**after)])
    monkeypatch.setattr(inv, "cache_snapshot", lambda _: next(snapshots))
    monkeypatch.setattr(single.build, "main", lambda *a, **k: {"builder": "synthetic"})
    report = single.run(root, options)
    assert report["decision"] == "hold" and reason in report["blockers"] and not report["cache_verified"]
    assert "local_id" not in report and not report["deployed"]


def test_real_staged_roles_only_select_the_cache_exporter(pilot, monkeypatch, tmp_path, capsys):
    engine = subprocess.run
    commands = []
    failures = []

    def run(cmd, **kwargs):
        if cmd[:3] != ["docker", "buildx", "build"]:
            return engine(cmd, **kwargs)
        assert kwargs["pass_fds"] == (55,)
        assert "--output=type=cacheonly" in cmd and "--tag" not in cmd and "--load" not in cmd
        assert "--network=none" in cmd and "--pull=false" in cmd and "--build-context" in cmd
        assert cmd[cmd.index("--builder") + 1] == "synthetic"
        commands.append(cmd)
        failure = failures.pop() if failures else None
        if failure == "interrupted":
            raise subprocess.CalledProcessError(1, cmd)
        params = {"frontend": "dockerfile.v0", "args": {"force-network-mode": "default" if failure == "network" else "none"}}
        data = {"buildx.build.provenance": {"invocation": {"parameters": params}},
                "buildx.build.ref": ("other" if failure == "changed" else "synthetic") + "/docker/solve"}
        if failure == "image":
            data["containerimage.digest"] = budget.IDENT
        budget.write(Path(cmd[cmd.index("--metadata-file") + 1]), data)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(inv, "cache_snapshot", lambda _: sample())
    # All ordinary candidates already exist, with no room for another tag or copy.
    limits = budget.write(tmp_path / "full", dict(budget.LIMITS, max_tags=3, max_ids=3, max_logical_bytes=30))
    for role, staged, local, *_ in pilot["receipts"]:
        before = local.read_bytes()
        args = ["--staged", *initial.completed.pin(staged), "--inputs", *pilot["inputs"], "--limits", *limits,
                "--scratch-directory", str(tmp_path), "--scratch-free-bytes", "10", "--peak-bytes", "20",
                "--cache-only", "50"]
        assert single.main(args) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["schema"] == "sim-platform-cache-only.v1" and result["role"] == role
        assert result["decision"] == "cache-only" and result["cache_verified"] and not result["deployed"]
        assert not {"local_id", "local_tag", "manifest_digest", "receipt_sha256"}.intersection(result)
        assert result["solve"]["build_ref"] == "synthetic/docker/solve" and local.read_bytes() == before
    assert len(commands) == 3
    for problem in ("network", "changed", "image", "interrupted"):
        failures.append(problem)
        assert single.main(args) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["decision"] == "hold" and result["blockers"] == ["cache-build-failed"]
        assert result["after"] == result["before"] and "solve" not in result
    # A changed cached copy of the builder inputs must fail before Docker runs.
    inspect = single.inspect_stage

    def skew(root, stage, *a):
        resources = inspect(root, stage, *a)
        stage["target_interpreter_checked"] = 0  # equal to False in Python, different in JSON
        return resources

    monkeypatch.setattr(single, "inspect_stage", skew)
    assert single.main(args) == 1
    assert json.loads(capsys.readouterr().out)["blockers"] == ["cache-build-failed"]
    assert len(commands) == 7
    with pytest.raises(SystemExit):
        single.main(args + ["--build", str(tmp_path / "would-be-image")])
