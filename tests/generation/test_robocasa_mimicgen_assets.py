from __future__ import annotations

import hashlib
import json
import os

import pytest

from local_platform import robocasa_assets as assets
from local_platform.native.content import canonical


@pytest.fixture
def installation(tmp_path):
    roots = {name: tmp_path / relative for name, relative in assets.TREES.items()}
    for name, directory in roots.items():
        directory.mkdir(parents=True)
        (directory / 'model.xml').write_text('<mujoco name="' + name + '"/>')
        (directory / 'sampling.yaml').write_text('objects: [cup, bowl]\n')
    external = tmp_path / 'retained-models'
    external.mkdir()
    (external / 'mesh.obj').write_bytes(b'v 0 0 0\nv 1 0 0\n')
    (roots['robocasa'] / 'linked').symlink_to(external, target_is_directory=True)
    ignored = roots['robocasa'] / '__pycache__'
    ignored.mkdir()
    (ignored / 'compiled.pyc').write_bytes(b'ignored')
    (roots['robocasa'] / 'cached.pyc').write_bytes(b'ignored')
    return tmp_path, roots, external


def test_complete_manifest_preserves_real_assets_and_distinguishes_manifest_only(installation):
    root, trees, external = installation
    original = (external / 'mesh.obj').read_bytes()
    result = assets.prepare_manifest(root, workers=2)
    raw = (root / assets.MANIFEST).read_bytes()
    payload = json.loads(raw)
    assert result['assets_verified'] is True
    assert result['manifest_sha256'] == hashlib.sha256(raw).hexdigest()
    assert result['file_count'] == 5
    assert any(row['relative_path'] == 'sampling.yaml' for row in payload['files'])
    linked = next(row for row in payload['files'] if row['relative_path'] == 'linked/mesh.obj')
    assert linked['resolved_path'] == str(external / 'mesh.obj')
    assert linked['sha256'] == hashlib.sha256(original).hexdigest()
    assert payload['links'][0]['target'] == str(external)
    assert (external / 'mesh.obj').read_bytes() == original
    assert assets.identity(root, expected_manifest_sha256=result['manifest_sha256']) == result
    unverified = assets.identity(root, expected_manifest_sha256=result['manifest_sha256'], fresh=False)
    assert unverified == dict(result, assets_verified=False)
    with pytest.raises(FileExistsError):
        assets.prepare_manifest(root)
    assert (root / assets.MANIFEST).read_bytes() == raw


def test_content_change_with_restored_mtime_is_detected(installation):
    root, trees, external = installation
    result = assets.prepare_manifest(root)
    path = external / 'mesh.obj'
    old = path.stat()
    path.write_bytes(path.read_bytes().replace(b'1', b'2'))
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert assets.identity(root, expected_manifest_sha256=result['manifest_sha256'], fresh=False)['assets_verified'] is False
    with pytest.raises(ValueError, match='content SHA256'):
        assets.identity(root, expected_manifest_sha256=result['manifest_sha256'])


@pytest.mark.parametrize('change', ['add', 'remove', 'rename', 'retarget'])
def test_leaf_or_link_changes_reject_before_hashing(installation, monkeypatch, change):
    root, trees, external = installation
    result = assets.prepare_manifest(root)
    if change == 'add':
        (trees['robosuite'] / 'new.yaml').write_text('new: asset')
    elif change == 'remove':
        (trees['robosuite'] / 'sampling.yaml').unlink()
    elif change == 'rename':
        (trees['robosuite'] / 'sampling.yaml').rename(trees['robosuite'] / 'renamed.yaml')
    else:
        replacement = root / 'same-content-other-target'
        replacement.mkdir()
        (replacement / 'mesh.obj').write_bytes((external / 'mesh.obj').read_bytes())
        (trees['robocasa'] / 'linked').unlink()
        (trees['robocasa'] / 'linked').symlink_to(replacement, target_is_directory=True)
    monkeypatch.setattr(assets, '_hash_file', lambda *args: pytest.fail('Changed tree must reject before reading big assets'))
    with pytest.raises(ValueError, match='leaf set'):
        assets.identity(root, expected_manifest_sha256=result['manifest_sha256'])


@pytest.mark.parametrize('kind', ['dangling', 'self_cycle', 'ancestor_cycle', 'fifo'])
def test_invalid_native_assets_never_create_manifest(installation, kind):
    root, trees, external = installation
    path = trees['robocasa'] / 'invalid'
    if kind == 'dangling':
        path.symlink_to(root / 'missing')
    elif kind == 'self_cycle':
        path.symlink_to(path)
    elif kind == 'ancestor_cycle':
        path.symlink_to(trees['robocasa'], target_is_directory=True)
    else:
        os.mkfifo(path)
    with pytest.raises(ValueError):
        assets.prepare_manifest(root)
    assert not (root / assets.MANIFEST).exists()


def test_tree_mutation_during_hash_does_not_publish_manifest(installation, monkeypatch):
    root, trees, external = installation
    original = assets._hash_file
    done = False
    def change_after_read(*args):
        nonlocal done
        result = original(*args)
        if not done:
            done = True
            (trees['robosuite'] / 'late.xml').write_text('<mujoco/>')
        return result
    monkeypatch.setattr(assets, '_hash_file', change_after_read)
    with pytest.raises(ValueError, match='tree changed during'):
        assets.prepare_manifest(root, workers=1)
    assert not (root / assets.MANIFEST).exists()


def test_manifest_bytes_are_pinned_and_symlink_destination_rejected(installation):
    root, trees, external = installation
    result = assets.prepare_manifest(root)
    manifest = root / assets.MANIFEST
    raw = manifest.read_bytes()
    manifest.write_bytes(raw + b'\n')
    for fresh in (False, True):
        with pytest.raises(ValueError, match='pinned SHA256'):
            assets.identity(root, expected_manifest_sha256=result['manifest_sha256'], fresh=fresh)
    manifest.unlink()
    manifest.symlink_to(external / 'mesh.obj')
    with pytest.raises(ValueError, match='symlinks'):
        assets.prepare_manifest(root)
    assert (external / 'mesh.obj').read_bytes() != raw


def test_ignored_python_cache_changes_do_not_change_native_identity(installation):
    root, trees, external = installation
    result = assets.prepare_manifest(root)
    (trees['robocasa'] / 'cached.pyc').write_bytes(b'changed cache')
    (trees['robocasa'] / '__pycache__' / 'dangling').symlink_to(root / 'absent')
    assert assets.identity(root, expected_manifest_sha256=result['manifest_sha256']) == result


def test_pinned_manifest_rejects_unsafe_duplicate_entry(installation):
    root, trees, external = installation
    assets.prepare_manifest(root)
    manifest = root / assets.MANIFEST
    payload = json.loads(manifest.read_bytes())
    payload['files'][0]['relative_path'] = '../outside'
    raw = canonical(payload)
    manifest.write_bytes(raw)
    with pytest.raises(ValueError, match='file binding'):
        assets.identity(root, expected_manifest_sha256=hashlib.sha256(raw).hexdigest(), fresh=False)


def test_catalog_checks_share_one_asset_snapshot_and_recheck_next_request(installation, monkeypatch):
    root, trees, _ = installation
    expected = assets.prepare_manifest(root)['manifest_sha256']
    collect = assets._collect
    inspected = []

    def count(*args, **kwargs):
        inspected.append(args[0])
        return collect(*args, **kwargs)

    monkeypatch.setattr(assets, '_collect', count)
    with assets.catalog_asset_checks():
        first = assets.identity(root, expected_manifest_sha256=expected)
        second = assets.identity(root, expected_manifest_sha256=expected)
    assert first == second and inspected == [root]
    (trees['robocasa'] / 'model.xml').write_text('<mujoco name="changed"/>')
    with assets.catalog_asset_checks(), pytest.raises(ValueError):
        assets.identity(root, expected_manifest_sha256=expected)


def test_evaluation_relocates_only_the_complete_pinned_asset_trees(tmp_path):
    from shutil import copytree

    original, cold = tmp_path / "installation", tmp_path / "pod"
    for tree, relative in assets.TREES.items():
        path = original / relative / "model.xml"
        path.parent.mkdir(parents=True)
        path.write_text(tree)
    fixed = assets.prepare_manifest(original)
    copytree(original, cold)
    checked = assets.identity(cold, expected_manifest_sha256=fixed["manifest_sha256"], portable=True)
    assert checked["content_digest"] == fixed["content_digest"]
    assert checked["trees"]["robocasa"]["resolved_path"] == str(cold / assets.TREES["robocasa"])
    (cold / assets.TREES["robocasa"] / "model.xml").write_text("changed")
    with pytest.raises(ValueError):
        assets.identity(cold, expected_manifest_sha256=fixed["manifest_sha256"], portable=True)
