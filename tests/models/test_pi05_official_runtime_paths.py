"""Official dependency names remain fixed while their installation paths move."""
import hashlib

import pytest

from scripts.validation.prepare_pi05_official_libero import verify_dependency_inputs


INPUTS = {
    ".runtimes/openpi-source/examples/libero/requirements.txt":
        ".runtimes/sources/openpi-source/examples/libero/requirements.txt",
    ".runtimes/libero-pi05-official-source/requirements.txt":
        ".runtimes/sources/libero-pi05-official-source/requirements.txt",
    ".runtimes/openpi-source/packages/openpi-client/pyproject.toml":
        ".runtimes/sources/openpi-source/packages/openpi-client/pyproject.toml",
}


@pytest.fixture
def dependency_inputs(tmp_path):
    expected = {}
    for logical_name, location in INPUTS.items():
        data = (logical_name + "\n").encode()
        path = tmp_path / location
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        expected[logical_name] = hashlib.sha256(data).hexdigest()
    return tmp_path, expected


def test_fixed_source_names_verify_new_locations_and_report_physical_paths(dependency_inputs):
    root, expected = dependency_inputs
    result = verify_dependency_inputs(root, expected)
    assert result == {INPUTS[name]: digest for name, digest in expected.items()}
    assert not (root / ".runtimes/openpi-source").exists()


@pytest.mark.parametrize("unexpected", [
    ".runtimes/unregistered-source/requirements.txt",
    ".runtimes/openpi-source/../outside.txt",
    ".runtimes/sources/openpi-source/examples/libero/requirements.txt",
    "/tmp/requirements.txt",
])
def test_only_the_complete_allowlisted_input_names_are_accepted(tmp_path, unexpected):
    # No files exist: rejection must happen before attempting to read any input.
    expected = dict.fromkeys(INPUTS, "unchanged")
    expected[unexpected] = expected.pop(next(iter(INPUTS)))
    with pytest.raises(RuntimeError, match="input names changed"):
        verify_dependency_inputs(tmp_path, expected)


def test_changed_dependency_bytes_do_not_preserve_source_verification(dependency_inputs):
    root, expected = dependency_inputs
    (root / next(iter(INPUTS.values()))).write_text("different dependency pin\n")
    with pytest.raises(RuntimeError, match="dependency input changed"):
        verify_dependency_inputs(root, expected)


def test_old_physical_tree_cannot_satisfy_missing_current_input(dependency_inputs):
    root, expected = dependency_inputs
    logical_name, location = next(iter(INPUTS.items()))
    old_path = root / logical_name
    old_path.parent.mkdir(parents=True)
    (root / location).rename(old_path)
    with pytest.raises(FileNotFoundError):
        verify_dependency_inputs(root, expected)
