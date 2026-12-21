"""Offline Git inputs for a clean regression checkout."""

import json
from pathlib import Path

import pytest

from scripts.dev import regression_source as source
from scripts.dev.build_capability_image import git
from .test_plan_image_updates import commit


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "--quiet", "--template=")
    initial = commit(root, obsolete="only in history")
    return root, initial, tmp_path / "snapshot"


def test_cli_copies_exactly_one_tree_without_host_state(project, monkeypatch, capsys):
    root, initial, output = project
    (root / "obsolete").unlink()
    runner = "scripts/dev/a tool\nwith spaces"
    files = {".gitignore": "*.private\n", ".gitattributes": "scripts/** export-ignore ident\n",
             runner: "$Id$\n", "copy": "$Id$\n"}
    tool = root / runner
    tool.parent.mkdir(parents=True)
    tool.touch(mode=0o755)
    head = commit(root, **files)
    tree = git(root, "rev-parse", "HEAD^{tree}")
    git(root, "remote", "add", "origin", "https://unused.invalid/repo")
    git(root, "config", "credential.helper", "unused")
    tool.write_text("dirty")
    (root / "copy").write_text("staged")
    git(root, "add", "copy")
    (root / "untracked").write_text("local")
    (root / "ignored.private").write_text("ignored")
    before = git(root, "status", "--porcelain", "--ignored")
    monkeypatch.setattr(source.build, "ROOT", root)
    with monkeypatch.context() as scoped:
        scoped.setenv("GIT_DIR", str(output / ".git"))
        scoped.setenv("GIT_TRACE2_EVENT", str(root / "trace"))
        scoped.setenv("GIT_TEMPLATE_DIR", str(root))
        source.main(["--commit", head, "--output", str(output)])
    assert git(root, "status", "--porcelain", "--ignored") == before
    root.rename(root.with_name("moved"))
    objects = git(output, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
    assert json.loads(capsys.readouterr().out) == dict(
        commit=head, tree=tree, files=len(files), bytes=sum(len(s.encode()) for s in files.values()),
        objects=len(objects),
    )
    assert initial not in objects
    assert set(objects) == set(git(output, "rev-list", "--objects", "--no-object-names", "HEAD").splitlines())
    assert git(output, "rev-list", "HEAD") == head
    assert git(output, "write-tree") == tree
    assert not git(output, "status", "--porcelain", "--ignored")
    assert not git(output, "remote")
    assert "credential" not in git(output, "config", "--local", "--list")
    assert not (output / ".git/hooks").exists()
    assert not (output / ".git/objects/info/alternates").exists()
    assert {name: (output / name).read_text() for name in files} == files
    assert (output / runner).stat().st_mode & 0o100


@pytest.mark.parametrize("mode", ["120000", "160000"])
def test_reject_link_and_submodule_before_checkout(project, mode):
    root, head, output = project
    oid = head if mode == "160000" else git(root, "rev-parse", "HEAD:obsolete")
    git(root, "update-index", "--add", "--cacheinfo", f"{mode},{oid},link")
    bad = git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "commit-tree", git(root, "write-tree"), "-m", "link")
    with pytest.raises(ValueError, match="regular files"):
        source.prepare(root, bad, output)
    assert not output.exists()


def test_reject_ambiguous_commit_and_output(project):
    root, head, output = project
    for invalid in ("HEAD", head[:12], git(root, "rev-parse", "HEAD^{tree}")):
        with pytest.raises(ValueError, match="full local commit"):
            source.prepare(root, invalid, output)
    output.mkdir()
    with pytest.raises(FileExistsError):
        source.prepare(root, head, output)
    link = output.parent / "alias"
    link.symlink_to(output, target_is_directory=True)
    for invalid in (Path("relative"), root / "snapshot", link / "snapshot", link):
        with pytest.raises(ValueError, match="absolute output"):
            source.prepare(root, head, invalid)
    assert not list(output.iterdir())


@pytest.mark.parametrize("step", ["checkout", "publish"])
def test_interrupted_checkout_does_not_publish_or_leave_a_pack(project, monkeypatch, step):
    root, head, output = project
    run = source._git

    def fail_checkout(path, *args, **kwargs):
        if args[0] == "checkout-index":
            raise OSError("interrupted checkout")
        return run(path, *args, **kwargs)

    def fail_publish(path, destination):
        raise OSError("interrupted publish")

    if step == "checkout":
        monkeypatch.setattr(source, "_git", fail_checkout)
    else:
        monkeypatch.setattr(Path, "rename", fail_publish)
    with pytest.raises(OSError, match="interrupted"):
        source.prepare(root, head, output)
    assert list(output.parent.iterdir()) == [root]
