"""Real committed files, dirty source paths and out-of-scope Helm consumers."""

from pathlib import Path
import subprocess

import pytest

from scripts.dev import release_chart as chart
from . import test_check_offline_build as materials


batch = materials.batch


@pytest.fixture
def repo(batch):
    return batch.repo


def make_chart(repo):
    root = repo / chart.CHART
    (root / "templates").mkdir(parents=True)
    (root / "Chart.yaml").write_bytes(b"apiVersion: v2\nname: simulated\nversion: 0.1.0\n")
    (root / "values.yaml").write_bytes(b"replicas: 1\n")
    (root / "templates/worker.yaml").write_bytes(b"worker: {{ .Values.replicas }}\n")
    (root / "templates/_helpers.tpl").write_bytes(b"template\n")
    materials.build.git(repo, "add", "--", chart.CHART)
    return materials.change(repo, "docs/chart.md")


def test_chart_has_exact_committed_contents_even_in_a_different_dirty_checkout(repo, tmp_path):
    commit = make_chart(repo)
    selected = repo / chart.CHART
    site = {"releaseHelm": [{"chart": str(selected), "namespace": "example"}, {"chart": chart.CHART}]}
    digest = chart.identity(repo, commit, site)
    files = {p.relative_to(selected): p.read_bytes() for p in selected.rglob("*") if p.is_file()}
    other = materials.change(repo, chart.CHART + "/values.yaml")
    (selected / "Chart.yaml").write_bytes(b"uncommitted")
    materials.build.git(repo, "add", "--", chart.CHART + "/Chart.yaml")
    (selected / "templates/secret.yaml").write_bytes(b"local-only")
    (selected / "templates/worker.yaml").unlink()
    before = materials.build.git(repo, "status", "--porcelain")
    path = chart.snapshot(repo, commit, digest, tmp_path / "frozen")
    assert {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()} == files
    assert materials.build.git(repo, "status", "--porcelain") == before
    assert chart.identity(repo, other, {}) != digest
    replacement = chart.consumer_site(site, path)
    assert [c["chart"] for c in replacement["releaseHelm"]] == [str(path)] * 2
    assert site["releaseHelm"][0]["chart"] == str(selected)
    with pytest.raises(FileExistsError):
        chart.snapshot(repo, commit, digest, path)
    with pytest.raises(ValueError):
        chart.snapshot(repo, other, digest, tmp_path / "other")
    assert not (tmp_path / "other").exists()


@pytest.mark.parametrize("fault", ["link", "submodule", "incomplete", "external", "unknown", "indirect", "ref"])
def test_chart_must_be_in_the_immutable_tree_and_written_only_to_private_scratch(repo, tmp_path, fault):
    commit = make_chart(repo)
    selected = repo / chart.CHART
    where = tmp_path / "output"
    site = {}
    if fault == "link":
        (selected / "templates/local").symlink_to("../values.yaml")
        materials.build.git(repo, "add", "--", chart.CHART)
    elif fault == "submodule":
        materials.build.git(repo, "update-index", "--add", "--cacheinfo",
                            "160000," + commit + "," + chart.CHART + "/templates/module")
    elif fault == "incomplete":
        materials.build.git(repo, "rm", "--quiet", "--", chart.CHART + "/values.yaml")
    elif fault == "external":
        site = {"releaseHelm": [{"chart": "oci://example.invalid/untested:current"}]}
    elif fault == "unknown":
        commit = "0" * 40
    elif fault == "ref":
        commit = "HEAD"
    else:
        link = tmp_path / "other"
        link.symlink_to(tmp_path, target_is_directory=True)
        where = link / "output"
    if fault in {"link", "submodule", "incomplete"}:
        commit = materials.change(repo, "docs/again.md")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        digest = chart.identity(repo, commit, site)
        chart.snapshot(repo, commit, digest, where)
    assert not Path(where).exists()
