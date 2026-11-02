"""Durable evidence tests; these do not run a simulator or qualify a model."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from local_platform.robocasa_execution import artifacts
from local_platform.robocasa_execution.artifacts import ArtifactError, EpisodeArtifacts


def raw_reference(root, relative, raw):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"path": relative, "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def test_canonical_json_and_trajectory_survive_store_reopen(tmp_path):
    root = tmp_path / "evidence"
    store = EpisodeArtifacts(root)
    value = {"状态": [None, True, False, 1, -0.5], "a": {"x": "line\n"}}
    state = store.write_json("case/state.json", value)
    assert state["path"] == "case/state.json"
    assert (root / state["path"]).read_bytes().startswith(b'{"a":')
    assert not (root / state["path"]).stat().st_mode & 0o111
    writer = store.trajectory("case/actions.jsonl")
    records = [{"step": 0, "action": [1.0, 2]}, {"step": 1, "success": True}]
    for record in records:
        writer.append(record)
    trajectory = writer.finish()
    assert trajectory == writer.finish()
    trajectory["path"] = "modified-return-value"
    trajectory = writer.finish()
    with pytest.raises(ArtifactError, match="closed"):
        writer.append({})
    reopened = EpisodeArtifacts(root)
    assert reopened.read_json(state) == value
    assert list(reopened.iterate_jsonl(trajectory)) == records
    assert not list(root.rglob(".robocasa-tmp-*"))


def test_empty_trajectory_and_partial_close_have_distinct_lifecycles(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    writer = store.trajectory("empty.jsonl")
    assert list(store.iterate_jsonl(writer.finish())) == []
    with pytest.raises(RuntimeError):
        with store.trajectory("partial.jsonl") as partial:
            partial.append({"step": 0})
            raise RuntimeError("interrupted")
    partial.close()
    assert (tmp_path / "partial.jsonl").read_bytes() == b'{"step":0}\n'
    with pytest.raises(ArtifactError, match="abandoned"):
        partial.finish()
    with pytest.raises(ArtifactError, match="overwriting"):
        store.trajectory("partial.jsonl")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"),
                                 {1: "coercion"}, (1, 2), b"binary", {"x": object()}, "\ud800"])
def test_writer_rejects_nonordinary_or_nonfinite_json(tmp_path, value):
    store = EpisodeArtifacts(tmp_path)
    with pytest.raises(ArtifactError):
        store.write_json("invalid.json", value)
    assert not (tmp_path / "invalid.json").exists()


def test_writer_rejects_cycles_and_nonobject_records(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    value = []
    value.append(value)
    with pytest.raises(ArtifactError):
        store.write_json("cycle.json", value)
    with store.trajectory("actions.jsonl") as writer:
        with pytest.raises(ArtifactError, match="objects"):
            writer.append([])
        with pytest.raises(ArtifactError):
            writer.append({"x": float("nan")})
    assert (tmp_path / "actions.jsonl").read_bytes() == b""


@pytest.mark.parametrize("raw", [b'{"x":1,"x":2}', b'{"x":{"a":1,"a":2}}', b"NaN", b"Infinity",
                               b"-Infinity", b"1e309", b'{"x": NaN}', b'{"x":1} trailing',
                               b'{"x": 1}', b'{"z":0,"a":1}', b'"\\ud800"', b'"\xff"',
                               b"", b"\x80\x04N."])
def test_reader_rejects_invalid_nonfinite_duplicate_or_noncanonical_json(tmp_path, raw):
    store = EpisodeArtifacts(tmp_path)
    ref = raw_reference(tmp_path, "external.json", raw)
    with pytest.raises(ArtifactError):
        store.read_json(ref)


@pytest.mark.parametrize("raw", [b'{"x":1,"x":2}\n', b'{"x":NaN}\n', b'{"x":1}', b'{}\r\n',
                               b"\n", b"[]\n", b"null\n", b'{"x":1e309}\n'])
def test_jsonl_reader_rejects_malformed_records(tmp_path, raw):
    store = EpisodeArtifacts(tmp_path)
    ref = raw_reference(tmp_path, "external.jsonl", raw)
    with pytest.raises(ArtifactError):
        list(store.iterate_jsonl(ref))


@pytest.mark.parametrize("path", ["", "/tmp/escape.json", "../escape.json", "ok/../../escape.json",
                                "a//x.json", "./x.json", "a/./x.json", "a/../x.json", "a/",
                                "a\\x.json", "C:x.json", "x\x00.json", "x\n.json", "x\x7f.json",
                                "\ud800", "x" * 256, "é" * 128, "/".join(["a"] * 33),
                                "/".join(["a" * 100] * 11), ".robocasa-tmp-interrupted"])
def test_paths_are_exact_bounded_relative_posix_paths(tmp_path, path):
    store = EpisodeArtifacts(tmp_path)
    with pytest.raises(ArtifactError):
        store.write_json(path, {})
    with pytest.raises(ArtifactError):
        store.trajectory(path)
    with pytest.raises(ArtifactError):
        store.read_json({"path": path, "sha256": "0" * 64, "size_bytes": 0})


def test_symbolic_links_in_root_parents_and_files_are_rejected(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    with pytest.raises(ArtifactError, match="symlinks"):
        EpisodeArtifacts(alias / "child")
    assert not (actual / "child").exists()
    store = EpisodeArtifacts(tmp_path / "store")
    (store.root / "outside").symlink_to(actual, target_is_directory=True)
    for write in (lambda: store.write_json("outside/state.json", {}),
                  lambda: store.trajectory("outside/actions.jsonl")):
        with pytest.raises(ArtifactError, match="symlinks"):
            write()
    ref = raw_reference(actual, "state.json", b"{}")
    (store.root / "state.json").symlink_to(actual / "state.json")
    with pytest.raises(ArtifactError, match="symlinks"):
        store.read_json(ref)
    with pytest.raises(ArtifactError, match="overwriting"):
        store.write_json("state.json", {})
    (store.root / "broken.json").symlink_to(actual / "missing.json")
    with pytest.raises(ArtifactError, match="overwriting"):
        store.write_json("broken.json", {})


def test_root_traversal_and_nonregular_files_are_rejected(tmp_path):
    with pytest.raises(ArtifactError, match="traversal"):
        EpisodeArtifacts(tmp_path / "unused" / ".." / "root")
    store = EpisodeArtifacts(tmp_path)
    os.mkfifo(tmp_path / "fifo")
    ref = {"path": "fifo", "sha256": hashlib.sha256(b"").hexdigest(), "size_bytes": 0}
    with pytest.raises(ArtifactError, match="regular"):
        store.read_json(ref)
    (tmp_path / "directory").mkdir()
    with pytest.raises(ArtifactError, match="regular"):
        store.read_json(dict(ref, path="directory"))
    (tmp_path / "file-parent").write_bytes(b"{}")
    with pytest.raises(ArtifactError, match="directories"):
        store.write_json("file-parent/state.json", {})


def test_existing_json_and_trajectory_cannot_be_overwritten(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    ref = store.write_json("immutable.json", {"old": True})
    for write in (lambda: store.write_json("immutable.json", {"new": True}),
                  lambda: store.trajectory("immutable.json")):
        with pytest.raises(ArtifactError, match="overwriting"):
            write()
    assert store.read_json(ref) == {"old": True}


def test_atomic_publish_refuses_target_created_after_initial_check(tmp_path, monkeypatch):
    store = EpisodeArtifacts(tmp_path)
    original = artifacts.os.link

    def competing_link(source, destination, **kwargs):
        Path(destination).write_bytes(b"existing-owner")
        return original(source, destination, **kwargs)

    monkeypatch.setattr(artifacts.os, "link", competing_link)
    with pytest.raises(ArtifactError, match="overwriting"):
        store.write_json("raced.json", {})
    assert (tmp_path / "raced.json").read_bytes() == b"existing-owner"
    assert not list(tmp_path.glob(".robocasa-tmp-*"))


def test_abandoned_temporary_json_cannot_be_adopted(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    ref = raw_reference(tmp_path, ".robocasa-tmp-interrupted", b"{}")
    with pytest.raises(ArtifactError, match="unsafe"):
        store.read_json(ref)
    assert store.read_json(store.write_json("state.json", {"new": True})) == {"new": True}
    assert (tmp_path / ref["path"]).read_bytes() == b"{}"


@pytest.mark.parametrize("changed", [b'{"x":2}', b'{"x":10}', b""])
def test_read_checks_both_exact_size_and_hash(tmp_path, changed):
    store = EpisodeArtifacts(tmp_path)
    ref = store.write_json("state.json", {"x": 1})
    (tmp_path / "state.json").write_bytes(changed)
    with pytest.raises(ArtifactError, match="size|SHA256"):
        store.read_json(ref)


def test_jsonl_verifies_entire_hash_before_yielding_even_first_record(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    with store.trajectory("actions.jsonl") as writer:
        writer.append({"x": 1})
        writer.append({"x": 2})
        ref = writer.finish()
    (tmp_path / "actions.jsonl").write_bytes(b'{"x":1}\n{"x":3}\n')
    with pytest.raises(ArtifactError, match="SHA256"):
        next(store.iterate_jsonl(ref))


@pytest.mark.parametrize("changes", [{"size_bytes": True}, {"size_bytes": -1}, {"size_bytes": 2.0},
                                    {"sha256": "A" * 64}, {"sha256": "0" * 63}, {"extra": 1}])
def test_reference_metadata_is_strict(tmp_path, changes):
    store = EpisodeArtifacts(tmp_path)
    ref = store.write_json("state.json", {})
    with pytest.raises(ArtifactError, match="reference"):
        store.read_json(dict(ref, **changes))
    with pytest.raises(ArtifactError, match="reference"):
        store.read_json({"path": "state.json"})


def test_document_and_trajectory_file_bounds_precede_reading(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    assert artifacts.MAX_JSON_BYTES == 16 * 1024 * 1024
    assert artifacts.MAX_TRAJECTORY_BYTES == 64 * 1024 * 1024
    for name, limit, read in (("huge.json", artifacts.MAX_JSON_BYTES, store.read_json),
                              ("huge.jsonl", artifacts.MAX_TRAJECTORY_BYTES,
                               lambda ref: list(store.iterate_jsonl(ref)))):
        with (tmp_path / name).open("wb") as output:
            output.truncate(limit + 1)
        ref = {"path": name, "size_bytes": limit + 1, "sha256": "0" * 64}
        with pytest.raises(ArtifactError, match="oversized"):
            read(ref)
        with pytest.raises(ArtifactError, match="size"):
            read(dict(ref, size_bytes=0))


def test_record_limit_includes_newline_and_is_enforced_on_write_and_read(tmp_path):
    store = EpisodeArtifacts(tmp_path)
    assert artifacts.MAX_RECORD_BYTES == 1024 * 1024
    # {"x":""}\n occupies nine bytes before the string payload.
    exact = {"x": "a" * (artifacts.MAX_RECORD_BYTES - 9)}
    with store.trajectory("exact.jsonl") as writer:
        writer.append(exact)
        ref = writer.finish()
    assert ref["size_bytes"] == artifacts.MAX_RECORD_BYTES
    assert list(store.iterate_jsonl(ref)) == [exact]
    with store.trajectory("oversized.jsonl") as writer:
        with pytest.raises(ArtifactError, match="byte limit"):
            writer.append({"x": exact["x"] + "a"})
    ref = raw_reference(tmp_path, "external.jsonl", b'{"x":"' + b"a" * artifacts.MAX_RECORD_BYTES + b'"}\n')
    with pytest.raises(ArtifactError, match="record exceeds"):
        next(store.iterate_jsonl(ref))


def test_small_limits_check_total_file_size_before_mutation(tmp_path, monkeypatch):
    store = EpisodeArtifacts(tmp_path)
    monkeypatch.setattr(artifacts, "MAX_JSON_BYTES", 2)
    assert store.read_json(store.write_json("exact.json", {})) == {}
    with pytest.raises(ArtifactError, match="byte limit"):
        store.write_json("too-large.json", {"x": 1})
    monkeypatch.setattr(artifacts, "MAX_TRAJECTORY_BYTES", 6)
    with store.trajectory("actions.jsonl") as writer:
        writer.append({})
        writer.append({})
        with pytest.raises(ArtifactError, match="byte limit"):
            writer.append({})
        ref = writer.finish()
    assert ref["size_bytes"] == 6
    assert list(store.iterate_jsonl(ref)) == [{}, {}]


def test_file_sync_precedes_publish_and_directory_sync_precedes_return(tmp_path, monkeypatch):
    store = EpisodeArtifacts(tmp_path)
    events = []
    original_sync, original_link = artifacts.os.fsync, artifacts.os.link

    def sync(descriptor):
        events.append(("directory" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file",
                       os.fstat(descriptor).st_ino))
        return original_sync(descriptor)

    def link(source, destination, **kwargs):
        assert ("file", Path(source).stat().st_ino) in events
        events.append(("publish", 0))
        return original_link(source, destination, **kwargs)

    monkeypatch.setattr(artifacts.os, "fsync", sync)
    monkeypatch.setattr(artifacts.os, "link", link)
    store.write_json("state.json", {})
    assert [kind for kind, _ in events] == ["file", "publish", "directory"]
    writer = store.trajectory("actions.jsonl")
    events.clear()
    for index in range(6):
        writer.append({"step": index})
        assert len(events) == index + 1
        assert events[-1][0] == "file"
    writer.finish()
    assert [kind for kind, _ in events[-2:]] == ["file", "directory"]


def test_failed_sync_never_returns_a_reference_or_publishes_json(tmp_path, monkeypatch):
    store = EpisodeArtifacts(tmp_path)
    writer = store.trajectory("partial.jsonl")
    original = artifacts.os.fsync

    def failing_sync(descriptor):
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("injected storage failure")
        return original(descriptor)

    monkeypatch.setattr(artifacts.os, "fsync", failing_sync)
    with pytest.raises(OSError, match="storage failure"):
        store.write_json("state.json", {})
    assert not (tmp_path / "state.json").exists()
    assert not list(tmp_path.glob(".robocasa-tmp-*"))
    with pytest.raises(OSError, match="storage failure"):
        writer.append({})
    with pytest.raises(ArtifactError, match="abandoned"):
        writer.finish()
    assert (tmp_path / "partial.jsonl").exists()


def test_artifact_module_imports_without_numpy_or_site_packages():
    result = subprocess.run([sys.executable, "-S", "-c",
                             "import sys; from local_platform.robocasa_execution.artifacts "
                             "import EpisodeArtifacts; assert 'numpy' not in sys.modules"],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
