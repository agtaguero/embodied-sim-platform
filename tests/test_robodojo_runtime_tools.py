"""Native recording must not borrow an executable from another environment."""
import hashlib
import json
from pathlib import Path

import pytest

from local_platform.robodojo.runtime_tools import native_tools
from local_platform.robodojo.contracts import MAX_JSON_BYTES


@pytest.fixture
def tool(tmp_path):
    environment = tmp_path / ".runtimes/envs/robodojo"
    binary = environment / "lib/encoder"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"fixture executable")
    binary.chmod(0o755)
    (environment / "bin").mkdir()
    spec = tmp_path / "config/runtime-specs/robodojo/source.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"native_tools": {"ffmpeg": {"path": "lib/encoder", "version": "fixture",
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}}}))
    return tmp_path, binary, environment / "bin/ffmpeg"


def test_initialize_reuses_binary_and_read_only_check_requires_entry(tool):
    root, binary, entry = tool
    with pytest.raises(ValueError, match="initialize"):
        native_tools(root)
    assert not entry.exists()
    initialized = native_tools(root, initialize=True)
    assert native_tools(root) == native_tools(root, initialize=True) == initialized
    assert entry.is_symlink() and entry.resolve() == binary
    assert not Path(entry.readlink()).is_absolute()
    assert initialized["ffmpeg"]["binary"] == str(binary)


def test_foreign_entry_is_never_replaced(tool):
    root, _, entry = tool
    foreign = root / "other-env-encoder"
    foreign.write_bytes(b"foreign")
    entry.symlink_to(foreign)
    with pytest.raises(ValueError, match="foreign native"):
        native_tools(root, initialize=True)
    assert entry.resolve() == foreign


def test_changed_or_nonexecutable_binary_is_rejected(tool):
    root, binary, entry = tool
    native_tools(root, initialize=True)
    binary.chmod(0o644)
    with pytest.raises(ValueError, match="fixed executable"):
        native_tools(root)
    binary.chmod(0o755)
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError, match="fixed executable"):
        native_tools(root)
    assert entry.resolve() == binary


def test_encoder_binary_can_exceed_the_json_evidence_budget(tool):
    root, binary, _ = tool
    binary.write_bytes(b"e" * (MAX_JSON_BYTES + 1))
    spec = root / "config/runtime-specs/robodojo/source.json"
    value = json.loads(spec.read_text())
    value["native_tools"]["ffmpeg"]["sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
    spec.write_text(json.dumps(value))
    assert native_tools(root, initialize=True)["ffmpeg"]["binary"] == str(binary)


def test_foreign_command_directory_is_not_written(tool):
    root, _, entry = tool
    foreign = root / "unrelated-bin"
    foreign.mkdir()
    entry.parent.rmdir()
    entry.parent.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ValueError, match="command directory"):
        native_tools(root, initialize=True)
    assert list(foreign.iterdir()) == []
