"""Bind nested Python projects to one sparse Git checkout without installing them."""

from importlib.metadata import distribution
import json
from pathlib import Path
import runpy

import pytest

from scripts.dev import build_capability_image as build


PARENT = "openpi-source"
MEMBER = "packages/openpi-client"
CLIENT = dict(checkout=PARENT, directory=PARENT + "/" + MEMBER, distribution="openpi-client", version="0.1.0")
ROOT = dict(directory=PARENT, distribution="openpi", version="0.1.0")
SITE = "https://example.invalid/project.git"


def commit(directory):
    build.git(directory, "add", ".")
    build.git(directory, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "workspace")
    return build.git(directory, "rev-parse", "HEAD")


def project(path, name):
    package = path / "src" / name.replace("-", "_")
    package.mkdir(parents=True)
    (package / "__init__.py").write_bytes(b"")
    (path / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion="0.1.0"\n')


@pytest.fixture
def workspace(tmp_path):
    repo = tmp_path / "origin"
    project(repo, "openpi")
    project(repo / MEMBER, "openpi-client")
    (repo / "omitted.bin").write_bytes(b"not a build input")
    build.git(repo, "init", "-q", "--template=")
    rev = commit(repo)
    record = dict(destination=PARENT, repository=SITE, paths=["pyproject.toml", "src", "packages"], commit=rev)
    location = tmp_path / "staged"
    build.sparse_source(repo, rev, record["paths"], location / PARENT)
    return location, record


def test_member_and_root_share_one_pinned_tree_and_keep_install_order(workspace):
    sources, record = workspace
    runtime = {"editable_sources": [CLIENT, ROOT]}
    assert build.editable_settings(runtime) == runtime
    for package in build.editable_packages(runtime):
        build.bind_editable(sources, [record], package)
    root = sources / PARENT
    assert not (root / "omitted.bin").exists() and not (root / MEMBER / ".git").exists()
    assert build.git(root / MEMBER, "rev-parse", "HEAD") == record["commit"]
    assert build.git(root, "config", "remote.origin.url") == SITE


@pytest.mark.parametrize("bad", [
    {"checkout": "other"}, {"checkout": CLIENT["directory"]}, {"directory": "openpi-source-other/packages/client"},
    {"directory": PARENT + "/../other"}, {"directory": PARENT + "/.git/project"},
    {"directory": PARENT + "//client"}, {"directory": PARENT + "/client/"}, {"directory": "/tmp/client"},
    {"checkout": ""}, {"checkout": None}, {"dir": "unknown"},
])
def test_workspace_paths_cannot_escape_or_alias_the_checkout(bad):
    with pytest.raises(ValueError, match="editable"):
        build.editable_packages({"editable_source": {**CLIENT, **bad}})


@pytest.mark.parametrize("fault", ["commit", "nested-git", "unselected", "missing-installer", "missing-module",
                                   "different-bytes", "symlink", "unregistered", "other-owner", "rebind"])
def test_member_needs_its_own_selected_code_and_installer_from_the_right_tree(workspace, fault):
    sources, record = workspace
    folder = sources / CLIENT["directory"]
    records, package = [record], CLIENT.copy()
    if fault == "commit":
        record["commit"] = "b" * 40
    elif fault == "nested-git":
        build.git(folder, "init", "-q", "--template=")
    elif fault == "unselected":
        record["paths"] = ["pyproject.toml", "src", MEMBER + "/src"]
    elif fault == "missing-installer":
        (folder / "pyproject.toml").unlink()
    elif fault == "missing-module":
        (folder / "src/openpi_client/__init__.py").unlink()
    elif fault == "different-bytes":
        (folder / "pyproject.toml").write_text("other bytes")
    elif fault == "symlink":
        (folder / "pyproject.toml").unlink()
        (folder / "pyproject.toml").symlink_to(sources / PARENT / "pyproject.toml")
    elif fault == "unregistered":
        records = []
    elif fault == "other-owner":
        records.append(dict(record, destination=PARENT + "/packages"))
    elif fault == "rebind":
        package.pop("checkout")
    with pytest.raises(ValueError):
        build.bind_editable(sources, records, package)


@pytest.mark.parametrize("name", ["XPolicyLab", "third_party/IsaacLab"])
def test_members_inside_a_registered_submodule_keep_the_real_gitlink(tmp_path, name):
    root = tmp_path / "root"
    repo = tmp_path / "vendor"
    member = "policy/Pi_05/openpi"
    project(repo / member, "openpi")
    project(repo / member / MEMBER, "openpi-client")
    build.git(repo, "init", "-q", "--template=")
    rev = commit(repo)
    root.mkdir()
    build.git(root, "init", "-q", "--template=")
    (root / ".gitmodules").write_text(f'[submodule "{name}"]\n\tpath = {name}\n\turl = {SITE}\n')
    build.git(root, "add", ".gitmodules")
    build.git(root, "update-index", "--add", "--cacheinfo", f"160000,{rev},{name}")
    build.git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "parent")
    build.sparse_source(repo, rev, [member], root / name)
    records = [dict(destination="root", paths=[".gitmodules"], commit=build.git(root, "rev-parse", "HEAD")),
               dict(destination="root/" + name, paths=[member], repository=None, commit=rev)]
    packages = [dict(p, checkout="root/" + name, directory="root/" + name + "/" + member + p["directory"][len(PARENT):])
                for p in (CLIENT, ROOT)]
    for package in build.editable_packages({"editable_sources": packages}):
        build.bind_editable(tmp_path, records, package)
    assert build.git(root / name, "config", "remote.origin.url") == SITE
    with pytest.raises(ValueError):
        build.bind_editable(tmp_path, [dict(records[0], paths=[".gitmodules", name]), records[1]],
                            dict(packages[0], checkout="root"))
    with pytest.raises(ValueError):
        build.bind_editable(tmp_path, [dict(records[0], commit="c" * 40), records[1]], packages[0])
    with pytest.raises(ValueError):
        build.bind_editable(tmp_path, [dict(records[0], paths=[]), records[1]], packages[0])
    if "/" in name:
        skipped = dict(destination="root/third_party", paths=[], commit="b" * 40)
        with pytest.raises(ValueError):
            build.bind_editable(tmp_path, [*records, skipped], packages[0])
    modules = root / ".gitmodules"
    modules.write_text(modules.read_text() + "# changed after staging\n")
    with pytest.raises(ValueError, match="registered tree"):
        build.bind_editable(tmp_path, records, packages[0])


def test_flat_setup_package_is_explicit_and_requires_all_three_pinned_files(tmp_path):
    repo = tmp_path / "origin"
    name = "source/isaaclab_tasks"
    path = repo / name
    (path / "isaaclab_tasks").mkdir(parents=True)
    (path / "isaaclab_tasks/__init__.py").write_bytes(b"")
    (path / "pyproject.toml").write_bytes(b"[build-system]\n")
    (path / "setup.py").write_bytes(b"raise AssertionError('must not run')\n")
    build.git(repo, "init", "-q", "--template=")
    record = dict(destination=PARENT, repository=SITE, paths=[name], commit=commit(repo))
    sources = tmp_path / "copy"
    build.sparse_source(repo, record["commit"], [name], sources / PARENT)
    package = dict(checkout=PARENT, directory=PARENT + "/" + name, layout="flat",
                   distribution="isaaclab-tasks", version="0.11.14")
    assert build.editable_packages({"editable_source": package}) == [package]
    build.bind_editable(sources, [record], package)
    for bad in (dict(package, layout="whatever"), dict(ROOT, layout="flat")):
        with pytest.raises(ValueError):
            build.editable_packages({"editable_source": bad})
    with pytest.raises(ValueError):
        build.bind_editable(sources, [record], {k: v for k, v in package.items() if k != "layout"})
    required = [name + "/" + f for f in ("pyproject.toml", "setup.py", "isaaclab_tasks/__init__.py")]
    for entry in required:
        with pytest.raises(ValueError):
            build.bind_editable(sources, [dict(record, paths=[p for p in required if p != entry])], package)
        selected = sources / PARENT / entry
        initial = selected.read_bytes()
        selected.write_bytes(initial + b"# changed\n")
        with pytest.raises(ValueError, match="registered tree"):
            build.bind_editable(sources, [record], package)
        selected.write_bytes(initial)


def test_installed_metadata_must_name_the_member_not_its_parent(tmp_path, monkeypatch):
    verify = runpy.run_path(str(build.ROOT / "config/kubernetes/images/install_native.py"))["verify_editables"]
    meta = tmp_path / "openpi_client-0.1.0.dist-info"
    meta.mkdir()
    (meta / "METADATA").write_text("Name: openpi-client\nVersion: 0.1.0\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert distribution("openpi-client").version == CLIENT["version"]
    for directory in (CLIENT["directory"], CLIENT["checkout"]):
        link = {"url": (Path("/app/.runtimes/sources") / directory).as_uri(), "dir_info": {"editable": True}}
        (meta / "direct_url.json").write_text(json.dumps(link))
        if directory == CLIENT["directory"]:
            verify([CLIENT])
        else:
            with pytest.raises(ValueError, match="Installed editable"):
                verify([CLIENT])
