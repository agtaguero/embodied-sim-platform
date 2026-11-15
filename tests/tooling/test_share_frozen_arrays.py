import copy
import json
import os

import numpy as np
import pytest

from local_platform.data_assets.dataset import safe_path
from scripts.dev import share_frozen_arrays as sharing
from scripts.dev.compact_uv_cache import fingerprint


def plan(tmp_path, count=2):
    directory = tmp_path / '.local-data/validation/finished'
    directory.mkdir(parents=True)
    keep = directory / 'canonical.npz'
    np.savez(keep, state=np.arange(6).reshape(3, 2))
    pairs = []
    for number in range(count):
        source = directory / f'old-{number}.npz'
        source.write_bytes(keep.read_bytes())
        pairs.append({'source': str(source.relative_to(tmp_path)),
                      'retain': str(keep.relative_to(tmp_path)),
                      'source_fingerprint': fingerprint(source),
                      'retained_fingerprint': fingerprint(keep),
                      'reason': 'Completed immutable validation; preserve report paths.'})
    return {'schema_version': sharing.SCHEMA, 'root': str(tmp_path), 'pairs': pairs}


def test_one_inode_preserves_strict_artifact_reads_and_bytes(tmp_path):
    value = plan(tmp_path)
    result = sharing.execute(value, tmp_path / 'journal.jsonl')
    assert result['shared_references'] == 2
    keep = tmp_path / value['pairs'][0]['retain']
    assert keep.stat().st_nlink == 3
    for pair in value['pairs']:
        source = tmp_path / pair['source']
        assert not source.is_symlink() and os.path.samefile(source, keep)
        with np.load(safe_path(source.parent, source.name), allow_pickle=False) as data:
            assert data['state'].tolist() == [[0, 1], [2, 3], [4, 5]]
    assert json.loads((tmp_path / 'journal.jsonl').read_text().splitlines()[-1])['event'] == 'completed'


def test_changed_second_source_prevents_all_replacements(tmp_path):
    value = plan(tmp_path)
    first = tmp_path / value['pairs'][0]['source']
    before = fingerprint(first)
    (tmp_path / value['pairs'][1]['source']).write_bytes(b'changed')
    with pytest.raises(ValueError, match='changed'):
        sharing.execute(value, tmp_path / 'journal.jsonl')
    assert fingerprint(first) == before and not (tmp_path / 'journal.jsonl').exists()


def test_rejects_platform_scope_symlinks_and_replacement_chains(tmp_path):
    value = plan(tmp_path)
    bad = copy.deepcopy(value)
    bad['pairs'][0]['source'] = '.local-data/platform/current.npz'
    with pytest.raises(ValueError, match='historical'):
        sharing.validate(bad)
    bad = copy.deepcopy(value)
    bad['pairs'][0]['retain'] = bad['pairs'][1]['source']
    with pytest.raises(ValueError, match='scheduled'):
        sharing.validate(bad)
    keep = tmp_path / value['pairs'][0]['retain']
    target = tmp_path / 'elsewhere.npz'
    keep.rename(target)
    keep.symlink_to(target)
    with pytest.raises(ValueError, match='changed'):
        sharing.validate(value)


def test_rejects_different_bytes_or_existing_shared_source(tmp_path):
    value = plan(tmp_path, 1)
    source = tmp_path / value['pairs'][0]['source']
    source.write_bytes(b'other')
    value['pairs'][0]['source_fingerprint'] = fingerprint(source)
    with pytest.raises(ValueError, match='differ'):
        sharing.validate(value)
    source.unlink()
    os.link(tmp_path / value['pairs'][0]['retain'], source)
    value['pairs'][0]['source_fingerprint'] = fingerprint(source)
    value['pairs'][0]['retained_fingerprint'] = fingerprint(source)
    with pytest.raises(ValueError, match='shared'):
        sharing.validate(value)


def test_read_only_directory_fails_before_any_replacement(tmp_path):
    value = plan(tmp_path)
    source = tmp_path / value['pairs'][1]['source']
    directory = source.parent / 'frozen'
    directory.mkdir()
    moved = directory / source.name
    source.rename(moved)
    value['pairs'][1]['source'] = str(moved.relative_to(tmp_path))
    value['pairs'][1]['source_fingerprint'] = fingerprint(moved)
    first = tmp_path / value['pairs'][0]['source']
    before = fingerprint(first)
    directory.chmod(0o555)
    try:
        with pytest.raises(ValueError, match='read-only'):
            sharing.execute(value, tmp_path / 'journal.jsonl')
        assert fingerprint(first) == before and not (tmp_path / 'journal.jsonl').exists()
    finally:
        directory.chmod(0o755)
