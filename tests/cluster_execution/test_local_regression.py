"""Software gate at the exact tested tree. Use a tiny independent Git checkout and real pytest."""

from hashlib import sha256
import json
from pathlib import Path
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
    assert os.environ["KUBECONFIG"] == os.devnull and os.environ["HELM_DRIVER"] == "memory"
    releases = pathlib.Path(os.environ["HELM_MEMORY_DRIVER_DATA"])
    assert releases.read_text().strip() == "[]"
    assert not list(pathlib.Path(os.environ["HELM_PLUGINS"]).iterdir())
    for key in ("HELM_PLUGINS", "HELM_CONFIG_HOME", "HELM_DATA_HOME", "HELM_CACHE_HOME"):
        assert pathlib.Path(os.environ[key]).parent == releases.parent
    assert "HELM_KUBEAPISERVER" not in os.environ
    pathlib.Path(os.environ['SIM_PLATFORM_DATA']).mkdir()
@pytest.mark.skip
def test_skipped():
    pass
@pytest.mark.native
def test_unselected():
    assert False
"""
    plugin = Path(gate.__file__).with_name("regression_collection.py")
    head = commit(root, **{"tests/test_sample.py": source, "scripts/dev/regression_collection.py": plugin.read_text()})
    monkeypatch.setattr(gate.single.build, "ROOT", root)
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", "not-for-tests")
    monkeypatch.setenv("SIM_PLATFORM_TEST_POSTGRES_DSN", "not-for-tests")
    monkeypatch.setenv("PYTHONPATH", "not-for-tests")
    monkeypatch.setenv("PGPASSWORD", "not-for-tests")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_skipped")
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "unused"))
    monkeypatch.setenv("HELM_KUBEAPISERVER", "https://unused.invalid")
    monkeypatch.setenv("HELM_PLUGINS", str(root))
    monkeypatch.setenv("HELM_DRIVER", "secret")
    return root, head, tmp_path / "output"


def test_container_reports_are_not_yet_a_gate(project, capsys):
    root, head, output = project
    gate.main(["--commit", head, "--output", str(output), "--reports-only"])
    claim = json.loads(capsys.readouterr().out)
    pin = claim.pop("receipt_sha256")
    assert not (output / gate.RECEIPT).exists()
    assert claim == gate._evidence(output, head, gate._tree(root, head))
    assert pin == sha256(gate.encode(claim)).hexdigest()
    collection = gate.single.pinned(output / gate.COLLECTION, claim["reports"][gate.COLLECTION])
    assert collection == dict(selection=gate.SELECTION, selected=["tests/test_sample.py::test_isolated",
                                                                  "tests/test_sample.py::test_skipped"],
                              deselected=["tests/test_sample.py::test_unselected"])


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


@pytest.mark.parametrize("name,value", [
    ("SIM_PLATFORM_TEST_NGINX", "/opt/fixture/nginx"),
    ("SIM_PLATFORM_TEST_NGINX_IMAGE", "sha256:" + "a" * 64),
])
def test_explicit_software_fixtures_reach_an_isolated_checkout(project, monkeypatch, tmp_path, name, value):
    root, _, output = project
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SIM_PLATFORM_TEST_NGINX", raising=False)
    monkeypatch.delenv("SIM_PLATFORM_TEST_NGINX_IMAGE", raising=False)
    monkeypatch.setenv(name, value)
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    monkeypatch.setenv("DOCKER_CONTEXT", "unrelated")
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/fixture.sock")
    monkeypatch.setenv("SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("SIM_PLATFORM_TEST_EVALUATOR_ROOT", str(tmp_path / "evaluators"))
    monkeypatch.setenv("SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE", "not-for-tests")
    monkeypatch.setenv("SIM_PLATFORM_TEST_ARTIFACT_CREDENTIAL_FILE", "not-for-tests")
    (tmp_path / "fixture").write_text(value)
    head = commit(root, **{"tests/test_fixtures.py": f"""import os, pathlib
def test_inputs():
    assert 'SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE' not in os.environ
    assert 'SIM_PLATFORM_TEST_ARTIFACT_CREDENTIAL_FILE' not in os.environ
    external = pathlib.Path(os.environ['SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT'])
    assert external / 'evaluators' == pathlib.Path(os.environ['SIM_PLATFORM_TEST_EVALUATOR_ROOT'])
    assert (external / 'fixture').read_text() == os.environ[{name!r}]
    assert 'DOCKER_CONTEXT' not in os.environ
    if {name!r} == 'SIM_PLATFORM_TEST_NGINX_IMAGE':
        assert os.environ['DOCKER_HOST'] == 'unix:///tmp/fixture.sock'
        config = pathlib.Path(os.environ['DOCKER_CONFIG'])
        assert config != external and not list(config.iterdir())
    else:
        assert 'DOCKER_HOST' not in os.environ and 'DOCKER_CONFIG' not in os.environ
"""})
    result = gate.run(root, head, output)
    assert (result["passed"], result["skipped"]) == (2, 1)
    assert str(tmp_path) not in (output / gate.RECEIPT).read_text()


def test_image_test_rejects_a_remote_docker_endpoint(project, monkeypatch):
    root, head, output = project
    monkeypatch.setenv("SIM_PLATFORM_TEST_NGINX_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setenv("DOCKER_HOST", "tcp://example.invalid:2376")
    with pytest.raises(ValueError, match="local Docker socket"):
        gate.run(root, head, output)
    assert not (output / gate.RECEIPT).exists()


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
