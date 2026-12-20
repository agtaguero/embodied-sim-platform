"""Software gate at the exact tested tree. Use a tiny independent Git checkout and real pytest."""

from hashlib import sha256
import json
import subprocess

import pytest

from scripts.dev import local_regression as gate
from .test_plan_image_updates import commit


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    gate.single.build.git(root, "init", "--quiet", "--template=")
    source = """import os, pathlib, pytest
def test_isolated():
    assert 'SIM_PLATFORM_DATABASE_CREDENTIAL_FILE' not in os.environ
    assert 'SIM_PLATFORM_TEST_POSTGRES_DSN' not in os.environ
    assert 'PGPASSWORD' not in os.environ
    assert 'PYTHONPATH' not in os.environ
    assert 'PYTEST_ADDOPTS' not in os.environ
    pathlib.Path(os.environ['SIM_PLATFORM_DATA']).mkdir()
@pytest.mark.skip
def test_skipped():
    pass
@pytest.mark.native
def test_unselected():
    assert False
"""
    head = commit(root, **{"tests/test_sample.py": source})
    monkeypatch.setattr(gate.single.build, "ROOT", root)
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", "not-for-tests")
    monkeypatch.setenv("SIM_PLATFORM_TEST_POSTGRES_DSN", "not-for-tests")
    monkeypatch.setenv("PYTHONPATH", "not-for-tests")
    monkeypatch.setenv("PGPASSWORD", "not-for-tests")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_skipped")
    return root, head, tmp_path / "output"


def test_success_counts_selected_cases_and_binds_private_outputs(project, capsys):
    root, head, output = project
    gate.main(["--commit", head, "--output", str(output)])
    result = json.loads(capsys.readouterr().out)
    pin = result.pop("receipt_sha256")
    receipt = output / gate.RECEIPT
    assert gate.verify(root, head, receipt, pin) == result
    assert (result["passed"], result["skipped"]) == (1, 1)
    assert str(root.parent) not in receipt.read_text()
    with pytest.raises(FileExistsError):
        gate.run(root, head, output)
    other = commit(root, **{"docs/change.md": "next"})
    with pytest.raises(ValueError, match="target commit"):
        gate.verify(root, other, receipt, pin)
    with pytest.raises(ValueError, match="Receipt changed"):
        gate.verify(root, head, receipt, "0" * 64)
    for name in ("pytest.log", "pytest.xml"):
        path = output / name
        raw = path.read_bytes()
        path.write_bytes(raw + b" ")
        with pytest.raises(ValueError, match="test reports"):
            gate.verify(root, head, receipt, pin)
        path.write_bytes(raw)
    receipt.write_text(json.dumps(dict(result, passed=True)))
    with pytest.raises(ValueError, match="test reports"):
        gate.verify(root, head, receipt, sha256(receipt.read_bytes()).hexdigest())


@pytest.mark.parametrize("change", ["untracked", "modified", "staged", "old", "short", "during", "inside", "link"])
def test_reject_dirty_moved_or_ambiguous_source_and_destination(project, monkeypatch, change):
    root, head, output = project
    if change == "untracked":
        (root / "extra").touch()
    elif change in ("modified", "staged"):
        (root / "tests/test_sample.py").write_text("pass")
        if change == "staged":
            gate.single.build.git(root, "add", "--all")
    elif change == "old":
        commit(root, **{"extra": ""})
    elif change == "short":
        head = head[:12]
    elif change == "during":
        before = gate._evidence

        def move(*args):
            result = before(*args)
            commit(root, **{"extra": "moved"})
            return result

        monkeypatch.setattr(gate, "_evidence", move)
    elif change == "inside":
        output = root / "results"
    else:
        output.symlink_to(root / "new")
    with pytest.raises(ValueError):
        gate.run(root, head, output)
    assert not (output / gate.RECEIPT).exists()


def test_failing_run_keeps_diagnostics_without_success_receipt(project):
    root, _, output = project
    head = commit(root, **{"tests/test_bad.py": "def test_bad(): assert False"})
    with pytest.raises(subprocess.CalledProcessError):
        gate.run(root, head, output)
    assert b"test_bad" in (output / "pytest.log").read_bytes()
    assert not (output / gate.RECEIPT).exists()


@pytest.mark.parametrize("case", ["<failure/>", "<error/>", "<skipped/>", "", "<", "</testcase><testcase>"])
def test_counters_cannot_mask_an_invalid_session(tmp_path, case):
    xml = tmp_path / "raw.xml"
    xml.write_text('<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
                   f'<testcase>{case}</testcase></testsuite></testsuites>')
    if case:
        with pytest.raises(ValueError):
            gate._counts(xml)
    else:
        assert gate._counts(xml) == {"passed": 1, "skipped": 0}
