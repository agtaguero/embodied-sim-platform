import hashlib

import pytest

from scripts.setup.prepare_generation_sources import retain_original


def test_complete_archive_survives_cache_removal_and_is_not_overwritten(tmp_path):
    raw=b'whole original release, including unused members'
    archive=tmp_path/'download.zip'; archive.write_bytes(raw)
    directory=tmp_path/'installed'; directory.mkdir()
    identity={'directory':str(directory),'source':{'archive':'zip','size_bytes':len(raw),
              'sha256':hashlib.sha256(raw).hexdigest()}}
    target=retain_original(identity,archive)
    assert target.read_bytes()==raw
    archive.unlink()
    assert retain_original(identity,archive)==target
    target.write_bytes(b'x'*len(raw))
    with pytest.raises(ValueError):retain_original(identity,archive)


def test_original_refuses_cache_link_and_preserves_unrelated_bytes(tmp_path):
    archive=tmp_path/'download.zip'; archive.write_bytes(b'unrelated')
    directory=tmp_path/'installed'; directory.mkdir()
    (directory/'source.zip').symlink_to(archive)
    with pytest.raises(ValueError,match='symlink'):
        retain_original({'directory':str(directory),'source':{'archive':'zip'}},archive)
    assert archive.read_bytes()==b'unrelated'


def test_full_hdf5_does_not_create_another_copy(tmp_path):
    assert retain_original({'source':{'archive':'hdf5'}},tmp_path/'unused') is None
