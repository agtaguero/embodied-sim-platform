"""A cache copy is removable only after an independently verified linked copy."""
import json
import os
from pathlib import Path
import shutil

import pytest

from scripts.dev import compact_uv_cache as tool


def string(value):
    encoded = value.encode()
    assert len(encoded) < 32
    return bytes([0xa0 + len(encoded)]) + encoded


def metadata(identifier="archive_12345678", *, revision=False):
    value = b"\x85" + string("id") + string(identifier)
    value += string("filename") + string("example-1.0-py3-none-any.whl")
    value += string("hashes") + b"\x90" + string("version") + b"\x00" + string("size") + b"\xc0"
    return b"\x92\x92\x01\x02" + value if revision else value + b"opaque HTTP trailer"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    source = tmp_path / ".cache/uv/wheels-v6/index/example/example/1.0-py3-none-any"
    retained = tmp_path / ".cache/uv/archive-v0/archive_12345678"
    retained.mkdir(parents=True)
    (retained / "module").mkdir()
    (retained / "module/file.py").write_bytes(b"print('preserved installed package')\n")
    (retained / "module/empty").mkdir()
    (retained / "alias").symlink_to("module/file.py")
    shutil.copytree(retained, source, symlinks=True)
    Path(str(source) + ".http").write_bytes(metadata())
    monkeypatch.setattr(tool, "process_references", lambda roots: {
        "referencing_pids": [], "inaccessible_same_user_pids": [], "other_user_pids": [], "host_init_visible": True})
    return tmp_path, source, retained


def plan_digest(plan):
    return tool.sha(tool.canonical(plan))


def test_two_stage_compaction_keeps_exact_bytes_and_removes_only_backup(cache):
    root, source, retained = cache
    plan = tool.make_plan(root)
    assert len(plan["pairs"]) == 1 and not plan["skipped"]
    before = tool.inventory(retained)
    execution = root / "execution.jsonl"
    tool.execute(plan, plan_digest(plan), execution)
    assert source.is_symlink() and source.resolve() == retained
    backup = next(source.parent.glob(source.name + ".codex-backup-*"))
    assert (backup / "module/file.py").read_bytes() == (source / "module/file.py").read_bytes()
    assert tool.inventory(retained) == before
    tool.cleanup(plan, plan_digest(plan), execution, root / "cleanup.jsonl")
    assert not backup.exists()
    assert tool.inventory(retained) == before
    assert (source / "module/file.py").read_bytes() == b"print('preserved installed package')\n"
    assert tool.make_plan(root)["pairs"] == []


def test_revision_metadata_also_binds_the_actual_archive(cache):
    root, source, _ = cache
    Path(str(source) + ".http").unlink()
    Path(str(source) + ".rev").write_bytes(metadata(revision=True))
    assert len(tool.make_plan(root)["pairs"]) == 1


@pytest.mark.parametrize("difference", ["bytes", "extra_pyc", "empty_directory", "mode", "symlink"])
def test_any_tree_difference_is_skipped_without_touching_files(cache, difference):
    root, source, retained = cache
    if difference == "bytes":
        (source / "module/file.py").write_bytes(b"different\n")
    elif difference == "extra_pyc":
        (source / "module/extra.pyc").write_bytes(b"not silently ignored")
    elif difference == "empty_directory":
        (source / "module/another").mkdir()
    elif difference == "mode":
        file = source / "module/file.py"
        file.chmod(file.stat().st_mode & ~0o200)
    else:
        (source / "alias").unlink()
        (source / "alias").symlink_to("module/empty")
    before = tool.inventory(source)
    plan = tool.make_plan(root)
    assert not plan["pairs"] and len(plan["skipped"]) == 1
    assert tool.inventory(source) == before and retained.is_dir()


@pytest.mark.parametrize("which", ["source", "retained", "metadata"])
def test_stale_plan_fails_before_any_move(cache, which):
    root, source, retained = cache
    plan = tool.make_plan(root)
    if which == "metadata":
        Path(str(source) + ".http").write_bytes(metadata("another_12345678"))
    else:
        changed = source if which == "source" else retained
        (changed / "module/file.py").write_bytes(b"changed after review")
    with pytest.raises(ValueError):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert not source.is_symlink() and source.is_dir()
    assert not list(source.parent.glob("*.codex-backup-*"))


def test_cleanup_refuses_changed_retained_copy_preserving_backup(cache):
    root, source, retained = cache
    plan = tool.make_plan(root)
    execution = root / "execution.jsonl"
    tool.execute(plan, plan_digest(plan), execution)
    (retained / "module/file.py").write_bytes(b"cache writer changed this")
    with pytest.raises(ValueError, match="changed"):
        tool.cleanup(plan, plan_digest(plan), execution, root / "cleanup.jsonl")
    backup = next(source.parent.glob(source.name + ".codex-backup-*"))
    assert (backup / "module/file.py").read_bytes() == b"print('preserved installed package')\n"


def test_in_use_cache_fails_without_mutation(cache, monkeypatch):
    root, source, _ = cache
    plan = tool.make_plan(root)
    monkeypatch.setattr(tool, "process_references", lambda roots: {
        "referencing_pids": [42], "inaccessible_same_user_pids": [], "other_user_pids": [], "host_init_visible": True})
    with pytest.raises(ValueError, match="in use"):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert source.is_dir() and not source.is_symlink()


def test_metadata_cannot_authorize_arbitrary_retained_directory(cache):
    root, source, _ = cache
    plan = tool.make_plan(root)
    plan["pairs"][0]["retain"] = ".cache/uv/archive-v0/../outside"
    with pytest.raises(ValueError):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert not source.is_symlink()


def test_incomplete_execution_journal_cannot_authorize_cleanup(cache):
    root, source, _ = cache
    plan = tool.make_plan(root)
    execution = root / "execution.jsonl"
    tool.execute(plan, plan_digest(plan), execution)
    execution.write_text("\n".join(execution.read_text().splitlines()[:-1]) + "\n")
    with pytest.raises(ValueError, match="completed matching plan"):
        tool.cleanup(plan, plan_digest(plan), execution, root / "cleanup.jsonl")
    assert list(source.parent.glob("*.codex-backup-*"))


def test_symlink_creation_failure_restores_source(cache, monkeypatch):
    root, source, _ = cache
    plan = tool.make_plan(root)
    def fail(*args, **kwargs):
        raise OSError("injected symlink failure")
    monkeypatch.setattr(tool.os, "symlink", fail)
    with pytest.raises(OSError, match="injected"):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert source.is_dir() and not source.is_symlink()
    assert not list(source.parent.glob("*.codex-backup-*"))


def test_cli_rejects_wrong_plan_sha_before_mutation(cache, monkeypatch):
    root, source, _ = cache
    plan = root / "plan.json"
    plan.write_bytes(tool.canonical(tool.make_plan(root)))
    monkeypatch.setattr("sys.argv", ["compact_uv_cache.py", "--plan", str(plan), "--execute", "--expect-plan-sha256", "wrong", "--journal", str(root / "exec.jsonl")])
    with pytest.raises(SystemExit):
        tool.main()
    assert not source.is_symlink()


def test_shared_source_hardlink_is_not_unlinked(cache):
    root, source, _ = cache
    os.link(source / "module/file.py", root / "installed.py")
    plan = tool.make_plan(root)
    assert not plan["pairs"] and "hardlinks" in plan["skipped"][0]["reason"]


def test_pid_isolated_inspection_cannot_authorize_execute(cache, monkeypatch):
    root, source, _ = cache
    plan = tool.make_plan(root)
    monkeypatch.setattr(tool, "process_references", lambda roots: {
        "referencing_pids": [], "inaccessible_same_user_pids": [], "other_user_pids": [], "host_init_visible": False})
    with pytest.raises(ValueError, match="PID-isolated"):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert not source.is_symlink()


def test_concurrent_compaction_is_rejected_before_moving(cache):
    root, source, _ = cache
    plan = tool.make_plan(root)
    with tool.mutation_lock(root):
        with pytest.raises(ValueError, match="Another cache compaction"):
            tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert not source.is_symlink()


def test_only_exact_reviewed_inaccessible_process_can_be_exempted(cache, monkeypatch):
    root, source, _ = cache
    plan = tool.make_plan(root)
    identity = {"pid": 2934, "uid": os.geteuid(), "starttime_ticks": 8123, "boot_id": "this-boot",
                "comm": "sd-pam", "cmdline": ["(sd-pam)"], "cmdline_sha256": "a" * 64}
    path = root / "exceptions.json"
    path.write_bytes(tool.canonical({"schema_version": "uv-cache-process-exemptions.v1",
        "entries": [{"identity": identity, "reason": "Host inventory confirms the OS session PAM helper"}]}))
    with pytest.raises(ValueError, match="reviewed SHA"):
        tool.load_exemptions(path, "wrong")
    exemptions = tool.load_exemptions(path, tool.sha(path.read_bytes()))
    monkeypatch.setattr(tool, "process_references", lambda roots: {
        "referencing_pids": [], "inaccessible_same_user_pids": [2934], "other_user_pids": [], "host_init_visible": True})
    monkeypatch.setattr(tool, "process_identity", lambda pid: dict(identity))
    with pytest.raises(ValueError, match="in use"):
        tool.execute(plan, plan_digest(plan), root / "unapproved.jsonl")
    execution = root / "execution.jsonl"
    tool.execute(plan, plan_digest(plan), execution, exemptions=exemptions)
    record = json.loads(execution.read_text().splitlines()[0])
    assert record["process_check"]["applied_process_exemptions"][0]["identity"] == identity
    assert record["process_check"]["process_exemptions_sha256"] == tool.sha(path.read_bytes())
    monkeypatch.setattr(tool, "process_identity", lambda pid: {**identity, "starttime_ticks": 99999})
    with pytest.raises(ValueError, match="identity changed"):
        tool.cleanup(plan, plan_digest(plan), execution, root / "cleanup.jsonl", exemptions=exemptions)
    assert list(source.parent.glob("*.codex-backup-*"))


def test_known_cache_reference_cannot_be_overridden_by_exemption(cache, monkeypatch):
    root, _, _ = cache
    plan = tool.make_plan(root)
    monkeypatch.setattr(tool, "process_references", lambda roots: {
        "referencing_pids": [2934], "inaccessible_same_user_pids": [], "other_user_pids": [], "host_init_visible": True})
    with pytest.raises(ValueError, match="in use"):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl", exemptions={"entries": [{"identity": {"pid": 2934}}]})


@pytest.mark.parametrize("phase", ["execute", "cleanup"])
def test_preserving_size_and_mtime_cannot_hide_rewritten_contents(cache, phase, monkeypatch):
    root, source, retained = cache
    # On the workstation, consecutive writes can have the same ctime tick.
    # Omit its distinguishing information here even on finer-grained filesystems.
    monkeypatch.setattr(tool, "FIELDS", tuple(k for k in tool.FIELDS if k != "st_ctime_ns"))
    plan = tool.make_plan(root)
    execution = root / "execution.jsonl"
    if phase == "cleanup":
        tool.execute(plan, plan_digest(plan), execution)
    path = retained / "module/file.py"
    before = path.stat()
    original = path.read_bytes()
    path.write_bytes(b"x" * len(original))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns
    entries = plan["pairs"][0]["retained_inventory"]
    expected = next(e["fingerprint"] for e in entries if e["path"] == "module/file.py")
    assert all(expected[k] == getattr(path.stat(), k) for k in tool.FIELDS)
    with pytest.raises(ValueError, match="changed after full SHA"):
        if phase == "execute":
            tool.execute(plan, plan_digest(plan), execution)
        else:
            tool.cleanup(plan, plan_digest(plan), execution, root / "cleanup.jsonl")
    if phase == "execute":
        assert not source.is_symlink()
    else:
        assert list(source.parent.glob("*.codex-backup-*"))


def test_replaced_inode_is_rejected_even_with_identical_bytes_and_mtime(cache):
    root, source, retained = cache
    plan = tool.make_plan(root)
    path = retained / "module/file.py"
    before = path.stat()
    replacement = root / "replacement.py"
    shutil.copy2(path, replacement)
    os.replace(replacement, path)
    assert path.stat().st_ino != before.st_ino
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    with pytest.raises(ValueError, match="changed after full SHA"):
        tool.execute(plan, plan_digest(plan), root / "execution.jsonl")
    assert not source.is_symlink()


def test_process_exiting_during_permission_check_is_recorded_not_exempted(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1/comm").write_text("systemd\n")
    process = proc / "424242"
    (process / "fd").mkdir(parents=True)
    (process / "maps").write_text("")
    (process / "cmdline").write_bytes(b"short-lived-helper\0")
    original = Path.read_text
    def exiting(path, *args, **kwargs):
        if path == process / "maps":
            shutil.rmtree(process)
            raise PermissionError("process exited during permission transition")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", exiting)
    report = tool.process_references([tmp_path / "cache"], proc=proc)
    assert report["inaccessible_same_user_pids"] == []
    assert report["transient_exited_pids"] == [424242]


@pytest.mark.parametrize("state", ["Z", "X"])
def test_terminal_process_requires_matching_lifetime_snapshots(tmp_path, monkeypatch, state):
    entry = tmp_path / "424242"
    entry.mkdir()
    def line(ticks, status=state):
        return "424242 (python) " + " ".join([status, "1", *(["0"] * 17), str(ticks)])
    (entry / "stat").write_text(line(1234))
    assert tool.exited_process(entry) == {"state": state, "starttime_ticks": 1234, "matching_terminal_reads": 2}
    original = Path.read_text
    values = iter([line(1234), line(4321)])
    monkeypatch.setattr(Path, "read_text", lambda path, *a, **kw: next(values) if path == entry / "stat" else original(path, *a, **kw))
    assert tool.exited_process(entry) is None


def test_live_process_is_never_classified_as_exited(tmp_path):
    entry = tmp_path / "424242"
    entry.mkdir()
    (entry / "stat").write_text("424242 (python) " + " ".join(["S", "1", *(["0"] * 17), "1234"]))
    assert tool.exited_process(entry) is None
