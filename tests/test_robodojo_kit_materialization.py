from pathlib import Path
import os

import pytest

from scripts.setup import materialize_robodojo_kit as kit


def fixture_tree(tmp_path):
    base = tmp_path / '.runtimes/envs/robodojo/lib/python3.11/site-packages/isaacsim/kit/data/Kit/Isaac-Sim/5.1/exts/3'
    base.mkdir(parents=True)
    for name in kit.EXTENSIONS:
        source = tmp_path / '.local-data/runtime-home/.local/share/ov/data/exts/v2' / name
        source.mkdir(parents=True)
        (source / 'module.py').write_text('unchanged official extension')
        (source / 'alias.py').symlink_to('module.py')
        (base / name).symlink_to(source)
    return base


def test_materialization_moves_unique_bytes_and_preserves_relative_links(tmp_path, monkeypatch):
    base = fixture_tree(tmp_path)
    plan = kit.plan(tmp_path)
    original = (base / kit.EXTENSIONS[0] / 'module.py').stat().st_ino
    monkeypatch.setattr(kit, '_require_idle', lambda *args: {'idle': True})
    result = kit.execute(plan, kit.digest(plan), tmp_path / 'journal.jsonl')
    assert result['changed'] == 2
    for name in kit.EXTENSIONS:
        assert not (base / name).is_symlink()
        assert (base / name / 'alias.py').read_text() == 'unchanged official extension'
    assert (base / kit.EXTENSIONS[0] / 'module.py').stat().st_ino == original
    assert all(not Path(row['source']).exists() for row in plan['extensions'])
    assert kit.plan(tmp_path)['extensions'] == []


def test_changed_source_is_rejected_before_removing_link(tmp_path, monkeypatch):
    base = fixture_tree(tmp_path)
    plan = kit.plan(tmp_path)
    (base / kit.EXTENSIONS[1] / 'module.py').write_text('changed')
    with pytest.raises(ValueError, match='plan changed'):
        kit.execute(plan, kit.digest(plan), tmp_path / 'journal.jsonl')
    assert all((base / name).is_symlink() for name in kit.EXTENSIONS)


def test_external_library_link_is_rejected(tmp_path):
    base = fixture_tree(tmp_path)
    (base / kit.EXTENSIONS[0] / 'external.py').symlink_to('/etc/passwd')
    with pytest.raises(ValueError, match='external symbolic link'):
        kit.plan(tmp_path)
