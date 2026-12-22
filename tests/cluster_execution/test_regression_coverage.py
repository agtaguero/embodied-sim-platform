"""Private, commit-bound pytest reports. No Docker, services or native workloads."""

from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import regression_coverage as coverage
from . import test_local_regression as local
from .test_local_build_budget import write
from .test_plan_image_updates import commit
from .test_regression_roles import xml
from .test_regression_services import _restart


suite, native, services, roles = coverage.suite, coverage.native, coverage.services, coverage.roles
project = local.project
ARTIFACT = "tests/control_plane/test_postgres_artifacts.py::test_version"
SKIPPED = ARTIFACT + "[False]"
PASSED = ARTIFACT + "[True]"
POSTGRES = "tests/control_plane/test_other.py::test_version[False]"
MARKED = "tests/control_plane/test_postgres_asset_workflows.py::test_api_role_records_native_sample_and_trial"


def test_real_session_retains_nested_class_and_parameter_boundaries(project):
    root, _, output = project
    head = commit(root, **{"tests/test_ids.py": """import pytest
class TestOuter:
    class TestInner:
        @pytest.mark.parametrize("value", [1], ids=["http://[::1]/a.py"])
        def test_url(self, value):
            assert value == 1
        @pytest.mark.gpu
        def test_gpu(self):
            assert False
        @pytest.mark.egl
        def test_egl(self):
            assert False
"""})
    reports = suite.run(root, head, output, reports_only=True)["reports"]
    index, deselected = coverage._collection(output, reports)
    cases = coverage._junit(output / "pytest.xml", reports)
    assert cases.keys() == index.keys() - deselected
    assert cases["tests.test_ids.TestOuter.TestInner", "test_url[http://[::1]/a.py]"] == "passed"
    assert {name for _, name in deselected} == {"test_gpu", "test_egl", "test_unselected"}


def _session(directory, name, nodes, skipped=0):
    directory.mkdir(parents=True, exist_ok=True)
    raw = xml(nodes, skipped)
    if name == "recovery":
        props = b'<properties><property name="independent_revisions" value="2"/></properties>'
        raw = raw.replace(b"<testcase ", props + b"<testcase ")
    (directory / f"{name}.xml").write_bytes(raw)
    (directory / f"{name}.log").write_bytes(b"private log")


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    repo.mkdir()
    coverage.single.build.git(repo, "init", "--quiet", "--template=")
    script = Path(roles.runner.__file__).read_text()
    head = commit(repo, **{roles.RUNNER: script})
    tree = suite._tree(repo, head)
    monkeypatch.setattr(coverage.single.build, "ROOT", repo)
    pairs = {}
    images = dict(builder="local", image_rows=1, image_rows_sha256="a" * 64)
    source = dict(source_commit=head, source_tree=tree, test_network="none", qualified=False, deployed=False)

    def offline(name, filename, evidence):
        folder = tmp_path / name
        inputs = dict(source=dict(commit=head, tree=tree), materials=dict(source_commit=head),
                      fixtures=dict(source_commit=head))
        if name == "sources":
            inputs["native_sources"] = dict(source_commit=head)
        if name == "services":
            inputs["services"] = dict(mode="all")
        _, pin = write(folder / "inputs.json", inputs)
        pairs[name] = write(folder / filename, dict(evidence, **source, inputs_sha256=pin, image_retired=True,
                                                    images_before=images, images_after=images))

    excluded = [MARKED]
    for name, tests in (("mesa", native.MESA), ("sources", native.SOURCES)):
        folder = tmp_path / name / "results/native"
        nodes = [path.replace(".", "/") + ".py::" + method
                 for path, method in (test.rsplit(".", 1) for test in sorted(tests))]
        excluded.extend(nodes)
        _session(folder, name, nodes)
        offline(name, "native-checks.json", native.evidence(folder, name, head, tree))
    for name, nodes in roles.runner.TESTS.items():
        folder = tmp_path / name
        excluded.extend(nodes)
        _session(folder, "pytest", nodes)
        record = dict(roles._reports(folder, name), **source, schema="sim-platform-role-checks.v1",
                      published=False, role=name, runner_sha256=sha256(script.encode()).hexdigest())
        pairs[name] = write(folder / "role-checks.json", record)
    folder = tmp_path / "services/results/services"
    _session(folder, "recovery", [services.RECOVERY])
    _session(folder, "registry", services.REGISTRY)
    _session(folder, "s3", [SKIPPED, PASSED])
    _session(folder, "postgres", [POSTGRES, MARKED])
    write(folder / "restart.json", _restart())
    offline("services", "service-checks.json", services.evidence(folder, "all", head, tree))

    folder = tmp_path / "suite/results/suite"
    skips = [SKIPPED, POSTGRES, *services.REGISTRY]
    selected = [*skips, PASSED]
    _session(folder, "pytest", selected, len(skips))
    write(folder / suite.COLLECTION, dict(selection=suite.SELECTION, selected=selected, deselected=excluded))
    report = suite._evidence(folder, head, tree)
    _, pin = write(folder / suite.RECEIPT, report)
    offline("suite", "runner.json", dict(schema="sim-platform-offline-regression.v1", receipt_sha256=pin,
                                         passed=1, skipped=len(skips)))
    return head, pairs


def _run(receipts, capsys, code=0):
    head, pairs = receipts
    args = ["--commit", head, "--runner", *pairs["suite"]]
    for name, pair in pairs.items():
        if name != "suite":
            args.extend(["--checks", *pair])
    assert coverage.main(args) == code
    output = capsys.readouterr()
    if code == 2:
        assert not output.out
        return output.err
    return json.loads(output.out)


def test_coverage_counts_each_identity_once_and_keeps_extra_recovery_separate(receipts, capsys):
    result = _run(receipts, capsys)
    assert result["complete"] and result["collected"] == result["passed"] == 35
    assert result["suite"] == dict(selected=7, passed=1, skipped=6, deselected=28)
    assert result["supplements"]["s3"] == dict(passed=2, from_skipped=1, from_deselected=0, already_passed=1, extra=0)
    assert result["supplements"]["postgres"]["from_deselected"] == 1
    assert result["repeated_passes"] == result["extra"] == 1
    assert result["extra_cases"] == [dict(classname="tests.control_plane.isolated_object_recovery",
                                          name="test_joint_recovery_without_primary")]
    assert not any(result[name] for name in ("failures", "errors", "uncovered", "missing_groups",
                                             "qualified", "published", "deployed"))


def test_missing_sessions_separate_skipped_from_marker_exclusions(receipts, capsys):
    _, pairs = receipts
    del pairs["services"], pairs["bench-libero"]
    result = _run(receipts, capsys, 1)
    assert not result["complete"] and result["missing_groups"] == ["bench-libero", "services"]
    assert result["uncovered"] == 9
    assert result["uncovered_skipped"] == sorted([SKIPPED, POSTGRES, *services.REGISTRY])
    assert result["uncovered_deselected"] == sorted([MARKED, *roles.runner.TESTS["bench-libero"]])


def test_equal_totals_with_another_parameter_do_not_cover_a_skipped_test(receipts, tmp_path, capsys):
    head, pairs = receipts
    directory = tmp_path / "services/results/services"
    _session(directory, "s3", [ARTIFACT + "[other]", PASSED])
    path = Path(pairs["services"][0])
    record = json.loads(path.read_bytes())
    record.update(services.evidence(directory, "all", head, record["source_tree"]))
    pairs["services"] = write(path, record)
    result = _run(receipts, capsys, 1)
    assert not result["complete"] and not result["missing_groups"]
    assert result["uncovered_skipped"] == [SKIPPED] and result["uncovered"] == 1
    assert result["passed"] == 34 and result["extra"] == 2


@pytest.mark.parametrize("filename", [
    "suite/runner.json", "suite/results/suite/regression.json", "suite/results/suite/collection.json",
    "suite/results/suite/pytest.xml", "suite/results/suite/pytest.log", "services/results/services/restart.json",
    "services/results/services/postgres.xml", "mesa/results/native/mesa.xml", "sources/inputs.json",
    "gen-maniskill/pytest.xml", "bench-libero/role-checks.json", "worker-lerobot-export/pytest.log",
])
def test_reject_drift_across_receipt_chain(receipts, tmp_path, capsys, filename):
    with (tmp_path / filename).open("ab") as stream:
        stream.write(b" ")
    assert "Invalid regression evidence" in _run(receipts, capsys, 2)


@pytest.mark.parametrize("group,change", [
    ("suite", dict(passed=True)), ("suite", dict(image_retired=False)), ("services", dict(mode="persistence")),
    ("mesa", dict(source_tree="0" * 40)), ("sources", dict(qualified=True)),
    ("worker-lerobot-export", dict(source_commit="f" * 40)), ("gen-maniskill", dict(runner_sha256="0" * 64)),
    ("bench-libero", dict(nodeids=[])), ("bench-libero", dict(published=True)),
])
def test_pinned_receipts_must_match_the_requested_run(receipts, capsys, group, change):
    _, pairs = receipts
    path = Path(pairs[group][0])
    pairs[group] = write(path, dict(json.loads(path.read_bytes()), **change))
    assert "Invalid regression evidence" in _run(receipts, capsys, 2)


def test_repeated_receipt_cannot_substitute_for_a_missing_role(receipts, capsys):
    _, pairs = receipts
    pairs["gen-maniskill"] = pairs["bench-libero"]
    assert "Duplicate" in _run(receipts, capsys, 2)


@pytest.mark.parametrize("fault,reason", [
    ("old", "Missing pinned collection"), ("wrong", "selected collection"), ("overlap", "Duplicate"),
    ("marker", "marker selection"), ("duplicate", "duplicate"), ("failed", "1 failures"),
])
def test_rebound_partial_or_inconsistent_reports_do_not_prove_coverage(receipts, tmp_path, capsys, fault, reason):
    _, pairs = receipts
    directory = tmp_path / "suite/results/suite"
    receipt = directory / suite.RECEIPT
    gate = json.loads(receipt.read_bytes())
    manifest = directory / suite.COLLECTION
    data = json.loads(manifest.read_bytes())
    if fault == "old":
        del gate["reports"][suite.COLLECTION]
    elif fault in {"duplicate", "failed"}:
        path = directory / "pytest.xml"
        raw = path.read_bytes()
        if fault == "duplicate":
            raw = raw.replace(b"test_version[True]", b"test_version[False]")
        else:
            raw = raw.replace(b"<skipped/>", b"<failure/>", 1).replace(b"<skipped/>", b"<error/>", 1)
        path.write_bytes(raw)
        gate["reports"][path.name] = suite._digest(path)
    else:
        if fault == "marker":
            data["selection"] = "not gpu"
        elif fault == "overlap":
            data["deselected"].append(SKIPPED)
        else:
            data["selected"][-1] = ARTIFACT + "[other]"
        _, gate["reports"][manifest.name] = write(manifest, data)
    runner = Path(pairs["suite"][0])
    _, pin = write(receipt, gate)
    pairs["suite"] = write(runner, dict(json.loads(runner.read_bytes()), receipt_sha256=pin))
    error = _run(receipts, capsys, 2)
    assert reason in error
    if fault == "failed":
        assert "1 errors" in error
