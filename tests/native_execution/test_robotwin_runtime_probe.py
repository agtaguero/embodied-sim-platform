"""CPU-only identity probe boundaries with tiny explicit synthetic inputs."""
import hashlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

from local_platform.robotwin_execution import native, probe
from local_platform.runners import robotwin


def test_importing_probe_or_worker_does_not_import_simulator_or_gpu_libraries():
    script = "import sys; import local_platform.robotwin_execution.probe; import local_platform.robotwin_serial.worker; print(','.join(sorted(set(sys.modules) & {'torch','jax','sapien','warp','envs','curobo'})))"
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=10)
    assert result.stdout.strip() == ""


@pytest.mark.parametrize("mutate", [False, True])
def test_batch_reuses_hashes_and_rejects_changed_snapshot(tmp_path, monkeypatch, mutate):
    monkeypatch.setattr(probe, "AssetBatch", lambda: SimpleNamespace(get=lambda *a: None, check=lambda: None))
    path = tmp_path / "native-source.py"
    path.write_text("synthetic-source")
    original_sha = native._sha
    reads = []

    def counted_sha(file):
        reads.append(file)
        return original_sha(file)

    calls = 0

    def inspect(source, task, difficulty):
        nonlocal calls
        calls += 1
        result = {"task_id": task, "difficulty": difficulty, "sha256": native._sha(path)}
        if mutate and calls == 1:
            path.write_text("changed-synthetic-source")
        return None, None, result, None

    monkeypatch.setattr(native, "_sha", counted_sha)
    monkeypatch.setattr(native, "inspect_runtime", inspect)
    monkeypatch.setattr(robotwin, "source_identity", lambda path: {"source_path": str(tmp_path)})
    monkeypatch.setattr(native.importlib.metadata, "distributions", lambda: [])
    configurations = [{"task_id": "synthetic-task", "difficulty": value} for value in ("easy", "hard")]
    if mutate:
        with pytest.raises(ValueError, match="changed"):
            probe.batch_identity(tmp_path, configurations)
    else:
        result = probe.batch_identity(tmp_path, configurations)
        assert len(result["items"]) == 2
        assert result["items"][0]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert reads == [path]


def test_batch_input_and_single_output_are_bounded(monkeypatch):
    with pytest.raises(ValueError, match="1..1000"):
        probe.batch_identity("/absent", [])
    monkeypatch.setattr(native, "inspect_runtime", lambda *args: (None, None, {"large": "x" * probe.MAX_IDENTITY_BYTES}, None))
    with pytest.raises(ValueError, match="exceeds"):
        probe.runtime_identity("/absent", "synthetic-task", "easy")


def test_installation_records_refresh_only_the_changed_selection(tmp_path, monkeypatch):
    from local_platform.robotwin_serial import preparation

    configurations = [dict(task_id="stack_blocks_two", difficulty=level) for level in ("easy", "hard")]
    signatures = dict(easy="first", hard="second")
    monkeypatch.setattr(preparation, "_signatures", lambda source, levels: {key: signatures[key] for key in levels})
    calls = []

    def inspect(source, requested, *, protocol_id):
        assert protocol_id == preparation.PROTOCOL_ID
        calls.append(requested)
        return {"items": [{**row, "source": signatures[row["difficulty"]]} for row in requested]}

    monkeypatch.setattr(preparation, "batch_identity", inspect)
    records = tmp_path / "records"
    first = preparation.prepare(tmp_path, configurations, records, installing=True)["items"]
    assert calls == [configurations]
    monkeypatch.setattr(native, "renderer_environment", lambda env: {"DISPLAY": ":17"})
    second = preparation.prepare(tmp_path, configurations[::-1], records)["items"]
    assert second == [{**row, "renderer_environment": {"DISPLAY": ":17"}} for row in reversed(first)]
    assert calls == [configurations]
    signatures["easy"] = "new"
    third = preparation.prepare(tmp_path, configurations, records)["items"]
    assert third[0]["source"] == "new" and third[1] == second[0]
    assert calls[-1] == configurations[:1]
    # A damaged record and a valid one filed under the wrong task/condition both require a fresh check.
    easy, hard = (records / level / "stack_blocks_two.json" for level in ("easy", "hard"))
    easy.write_bytes(hard.read_bytes())
    hard.write_text("{")
    preparation.prepare(tmp_path, configurations, records)
    assert calls == [configurations, configurations[:1], configurations]


def test_drift_during_installation_does_not_publish_records(tmp_path, monkeypatch):
    from local_platform.robotwin_serial import preparation

    request = [dict(task_id="stack_blocks_two", difficulty="easy")]
    snapshots = iter([{"easy": "before"}, {"easy": "after"}])
    monkeypatch.setattr(preparation, "_signatures", lambda *args: next(snapshots))
    monkeypatch.setattr(preparation, "batch_identity", lambda *args, **kwargs: {"items": request})
    directory = tmp_path / "records"
    with pytest.raises(ValueError, match="changed"):
        preparation.prepare(tmp_path, request, directory)
    assert not directory.exists()


def test_installation_signature_sees_restored_mtime_and_variant_coverage(robotwin_asset_fixtures_source, monkeypatch):
    from local_platform.robotwin_serial import preparation
    from tests.native_execution.robotwin_asset_fixtures import mutate

    source = robotwin_asset_fixtures_source
    (source / "assets/runtime-assets.json").write_text("{}")
    monkeypatch.setattr(robotwin, "source_identity", lambda _: {"source_path": str(source)})
    monkeypatch.setattr(preparation, "get_protocol", lambda _: {"sha256": "fixture", "sources": [{"files": []}]})
    monkeypatch.setattr(native, "platform_sources", lambda: [])
    monkeypatch.setattr(preparation.importlib.metadata, "distributions", lambda: [])
    first = preparation._signatures(source, {"easy", "hard"})
    mutate(source / "assets/background_texture/seen/0.png")
    second = preparation._signatures(source, {"easy", "hard"})
    assert first["hard"] != second["hard"] and first["easy"] == second["easy"]
    mutate(source / "assets/objects/bottle/texture.png")
    third = preparation._signatures(source, {"easy", "hard"})
    assert all(third[key] != second[key] for key in second)
