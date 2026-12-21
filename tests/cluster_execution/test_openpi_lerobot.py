"""Exercise LeRobot metadata and additive Git intake using a synthetic repository and disposable catalog."""

from hashlib import sha256
import json
import subprocess

import pytest

from scripts.dev import check_openpi_materials as check, ingest_openpi_source as intake, openpi_lerobot as source
from scripts.dev import build_capability_image as build, ingest_image_materials as ingest
from scripts.dev.image_materials import MaterialCatalog
from .test_ingest_image_materials import commit_source


PROJECT = b"""
[project]
name = "lerobot"
version = "0.1.0"
requires-python = ">=3.10"
readme = "README.md"
dependencies = ["imageio[ffmpeg]>=2", "av>=14; sys_platform == 'linux'", "skip; python_version > '3.11'"]
[project.urls]
homepage = "https://github.com/huggingface/lerobot"
[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
[tool.poetry]
requires-poetry = ">=2.1"
"""


def repository(tmp_path, metadata=PROJECT, code=b"raise AssertionError('must not execute')"):
    repo = tmp_path / "repo"
    (repo / "lerobot").mkdir(parents=True)
    files = {"lerobot/__init__.py": code, "lerobot/data.html": b"data", "pyproject.toml": metadata,
             "LICENSE": b"terms", "README.md": b"details"}
    for name, data in files.items():
        (repo / name).write_bytes(data)
    (repo / "omitted.mp4").write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
    revision = commit_source(repo, *files, "omitted.mp4")
    build.git(repo, "config", "core.bare", "true")
    repo = repo / ".git"
    rows = [{"path": k, "size": len(v), "sha256": sha256(v).hexdigest()} for k, v in sorted(files.items())]
    pin = dict(schema="sim-platform-openpi-lerobot-source.v1", repository=source.GIT, revision=revision,
               root_tree=build.git(repo, "rev-parse", "HEAD^{tree}"), file_count=len(rows),
               bytes=sum(r["size"] for r in rows),
               content_sha256=sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
    return repo, pin


@pytest.mark.parametrize("old,new", [
    (b"0.1.0", b"0.3.3"), (b">=3.10", b">=3.12"), (b"README.md", b"../README.md"),
    (b"poetry.core.masonry.api", b"custom"), (b'"poetry-core"', b'"poetry-core", "other"'),
    (b"[build-system]", b'[build-system]\nbackend-path = ["."]'),
    (b"[project]", b'[project]\ndynamic = ["dependencies"]'),
])
def test_matching_bytes_still_need_matching_metadata(tmp_path, old, new):
    repo, pin = repository(tmp_path, PROJECT.replace(old, new))
    target = tmp_path / "stage"
    source.stage(repo, pin, target, 0)
    with pytest.raises(ValueError, match="metadata"):
        source.inspect(target, pin, "0.1.0")


def test_selected_source_cannot_contain_lfs_or_borrow_other_git_data(tmp_path):
    repo, pin = repository(tmp_path, code=b"version https://git-lfs.github.com/spec/v1\n")
    with pytest.raises(ValueError, match="identity"):
        source.stage(repo, dict(pin, root_tree="a" * 40), tmp_path / "wrong", 0)
    with pytest.raises(ValueError, match="LFS"):
        source.stage(repo, pin, tmp_path / "pointer", 0)
    with pytest.raises(ValueError, match="lock"):
        source.contract(lambda _: json.dumps(pin).encode(), "a" * 40)


def test_checkout_inventory_includes_package_data_and_cannot_trust_git_head_alone(tmp_path):
    repo, pin = repository(tmp_path)
    target = tmp_path / "stage"
    source.stage(repo, pin, target, 0)
    (target / "lerobot/data.html").write_bytes(b"DATA")
    with pytest.raises(ValueError, match="inventory"):
        source.inspect(target, pin, "0.1.0")


@pytest.mark.parametrize("fault", ["version", "url", "extra", "edge", "inactive", "duplicate", "optional"])
def test_target_dependencies_require_the_exact_edges_as_well_as_versions(fault):
    project = source.tomllib.loads(PROJECT.decode())["project"]
    edges = [{"name": "av", "marker": "sys_platform == 'linux'"}, {"name": "imageio", "extra": ["ffmpeg"]}]
    packages = {"av": {"version": "14.4.0"}, "imageio": {"version": "2.37.0"},
                "lerobot": {"version": "0.1.0", "dependencies": edges}}
    active = {"av": [], "imageio": ["ffmpeg"], "lerobot": []}
    verified = source.dependencies(project, packages, active)
    assert verified["direct_versions"] == {"av": "14.4.0", "imageio": "2.37.0"}
    assert verified["selected_extras"] == {"imageio": ["ffmpeg"]}
    if fault == "version":
        packages["av"]["version"] = "13"
    elif fault == "url":
        project["dependencies"][0] = "imageio[ffmpeg] @ https://example.invalid/package"
    elif fault == "extra":
        active["imageio"] = []
    elif fault == "edge":
        edges[1].pop("extra")
    elif fault == "inactive":
        edges[0]["marker"] = "sys_platform == 'win32'"
    elif fault == "duplicate":
        edges.append(edges[0])
    else:
        active["lerobot"] = ["docs"]
    with pytest.raises(ValueError, match="LeRobot"):
        source.dependencies(project, packages, active)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    repo, pin = repository(tmp_path)
    tree = tmp_path / "base"
    build.sparse_source(repo, pin["revision"], ["LICENSE"], tree)
    items, objects, staged = {}, {}, {}
    ingest.register_source_pack(tree, "openpi-source", pin["revision"], items, objects, staged)
    root = tmp_path / "store"
    for digest, path in staged.items():
        ingest.publish(path, root / objects[digest]["path"], digest)
    doc = dict(schema="sim-local.materials-catalog.v1", batch="prior", objects=objects, items=items)
    manifest = root / "manifests/prior/catalog.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(ingest.encode(doc))
    checksum = sha256(manifest.read_bytes()).hexdigest()
    lock = {"openpi": pin["revision"], "lerobot": pin["revision"]}

    def git(root, *args):
        if args[0] == "rev-parse":
            return b"b" * 40
        name = root / args[2].partition(":")[2]
        return ingest.encode({source.LOCK: pin, check.LOCK: lock}[name])

    def audit(store, *, read, fork_digest, staged_lerobot=None):
        assert fork_digest == "c" * 64
        _, data = source.source(store, read, pin["revision"], "0.1.0", staged=staged_lerobot)
        return dict(lerobot=data, roles=[check.BASE_ROLE, check.FORK_ROLE], candidates={},
                    lock_sha256=sha256(read(check.LOCK)).hexdigest(), unlocked_products=["lerobot"])

    monkeypatch.setattr(intake.updates, "git", git)
    monkeypatch.setattr(check, "check", audit)
    return manifest, checksum, repo, "c" * 64, 0


def test_dry_run_then_append_reopens_only_the_selected_pack_and_keeps_parent(batch, tmp_path):
    manifest, checksum, repo, _, _ = batch
    preview = intake.run(*batch)
    assert preview["extension"] is None and not preview["lerobot"]["pack_present"]
    assert preview["lerobot"]["source_verified"] and not preview["built"] and not preview["installed"]
    with pytest.raises(ValueError, match="reviewed"):
        intake.run(*batch, append_sha256="0" * 64)
    assert list(manifest.parent.parent.iterdir()) == [manifest.parent]
    result = intake.run(*batch, append_sha256=preview["pack_sha256"])
    assert result["lerobot"]["pack_present"] and result["unlocked_products"] == ["lerobot"]
    receipt = result["extension"]
    assert receipt["new_blob_bytes"] == preview["pack_bytes"] and receipt["inputs"] == 1
    assert receipt["parent_sha256"] == sha256(manifest.read_bytes()).hexdigest() == checksum
    child = manifest.parent.parent / receipt["batch"] / "catalog.json"
    with pytest.raises(ValueError, match="already indexed"):
        intake.run(child, receipt["catalog_sha256"], *batch[2:])
    store = MaterialCatalog(child, receipt["catalog_sha256"], tmp_path)
    revision = result["lerobot"]["revision"]
    repo.rename(tmp_path / "moved")
    source_repo = store.repository(source.CHECKOUT, revision)
    assert build.git(source_repo, "cat-file", "blob", "HEAD:lerobot/data.html") == "data"
    with pytest.raises(subprocess.CalledProcessError):
        build.git(source_repo, "cat-file", "blob", "HEAD:omitted.mp4")


def test_bad_parent_or_indirect_checkout_cannot_publish_a_batch(batch, tmp_path):
    manifest, checksum, repo, repack, reserve = batch
    link = tmp_path / "other"
    link.symlink_to(repo)
    with pytest.raises(ValueError, match="bare"):
        intake.run(manifest, checksum, link, repack, reserve)
    doc = json.loads(manifest.read_bytes())
    doc["items"]["other"] = {"kind": "unknown", "state": "archived"}
    manifest.write_bytes(ingest.encode(doc))
    with pytest.raises(ValueError, match="earlier"):
        intake.run(manifest, sha256(manifest.read_bytes()).hexdigest(), repo, repack, reserve)
    assert list(manifest.parent.parent.iterdir()) == [manifest.parent]
