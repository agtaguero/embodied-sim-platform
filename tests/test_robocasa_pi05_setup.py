"""Small CPU-only fixtures for fixed assets, recovery and publication boundaries."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import time

import pytest

from scripts.setup import setup_robocasa_pi05 as setup


def item(data=b'checkpoint', kind='sha256'):
    digest = hashlib.sha256(data).hexdigest() if kind == 'sha256' else hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
    return {'path': 'params/blob', 'url': 'https://fixture.invalid/fixed', 'size': len(data),
            'digest_type': kind, 'digest': digest}


class Response(io.BytesIO):
    def __init__(self, data, status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = {'ETag': '"fixed"', 'Content-Length': str(len(data)), **headers}


def test_official_identity_is_inference_only():
    checkpoint, source = setup.load_specs()
    assert len(checkpoint['files']) == 20
    assert sum(f['size'] for f in checkpoint['files']) == 12440863932
    assert all('train_state' not in f['path'] for f in checkpoint['files'])
    assert len(source['files']) == 150
    assert hashlib.sha256(json.dumps(source['files'], sort_keys=True, separators=(',', ':')).encode()).hexdigest() == source['content_sha256']


@pytest.mark.parametrize('kind', ['sha256', 'git-blob-sha1'])
def test_download_checks_pinned_digest(tmp_path, kind):
    target = tmp_path / 'blob'
    setup.download(item(kind=kind), target, time.monotonic() + 10,
                   opener=lambda *a, **k: Response(b'checkpoint'))
    assert target.read_bytes() == b'checkpoint'
    assert not target.with_name('blob.part').exists()
    assert not target.with_name('blob.part.json').exists()


def partial(tmp_path, data=b'check'):
    target = tmp_path / 'blob'
    target.with_name('blob.part').write_bytes(data)
    setup.write_json(target.with_name('blob.part.json'), {
        'identity': {k: item()[k] for k in ('url', 'size', 'digest_type', 'digest')}, 'etag': '"fixed"'})
    return target


def test_resume_uses_strong_etag_exact_range_and_final_hash(tmp_path):
    target = partial(tmp_path)
    def opener(request, **kwargs):
        assert request.get_header('Range') == 'bytes=5-9'
        assert request.get_header('If-range') == '"fixed"'
        return Response(b'point', 206, **{'Content-Range': 'bytes 5-9/10'})
    setup.download(item(), target, time.monotonic() + 10, opener=opener)
    assert target.read_bytes() == b'checkpoint'


@pytest.mark.parametrize('status,headers', [
    (200, {}), (206, {'ETag': '"changed"', 'Content-Range': 'bytes 5-9/10'}),
    (206, {'Content-Range': 'bytes 0-4/10'}),
    (206, {'Content-Range': 'bytes 5-9/11'}),
    (206, {'Content-Range': 'bytes 5-9/10', 'Content-Length': '6'}),
    (206, {'ETag': 'W/"fixed"', 'Content-Range': 'bytes 5-9/10'}),
    (206, {'ETag': 'unquoted', 'Content-Range': 'bytes 5-9/10'}),
])
def test_resume_rejects_untrusted_headers_without_append(tmp_path, status, headers):
    target = partial(tmp_path)
    with pytest.raises(setup.SetupError):
        setup.download(item(), target, time.monotonic() + 10,
                       opener=lambda *a, **k: Response(b'point', status, **headers))
    assert target.with_name('blob.part').read_bytes() == b'check'
    assert not target.exists()


def test_truncation_retains_valid_resume_state(tmp_path):
    target = tmp_path / 'blob'
    with pytest.raises(setup.SetupError, match='Truncated'):
        setup.download(item(), target, time.monotonic() + 10,
                       opener=lambda *a, **k: Response(b'check', **{'Content-Length': '10'}))
    assert target.with_name('blob.part').read_bytes() == b'check'
    assert json.loads(target.with_name('blob.part.json').read_text())['etag'] == '"fixed"'


@pytest.mark.parametrize('data', [b'corruption', b'checkpointEXTRA'])
def test_bad_digest_or_oversize_never_publishes(tmp_path, data):
    with pytest.raises(setup.SetupError):
        setup.download(item(), tmp_path / 'blob', time.monotonic() + 10,
                       opener=lambda *a, **k: Response(data, **{'Content-Length': '10'}))
    assert not (tmp_path / 'blob').exists()


def test_completed_partial_is_verified_without_network(tmp_path):
    target = partial(tmp_path, b'checkpoint')
    setup.download(item(), target, time.monotonic() + 10,
                   opener=lambda *a, **k: pytest.fail('network should not be used'))
    assert target.read_bytes() == b'checkpoint'


def test_existing_corrupt_cache_is_not_overwritten(tmp_path):
    target = tmp_path / 'blob'
    target.write_bytes(b'corruption')
    with pytest.raises(setup.SetupError, match='Digest'):
        setup.download(item(), target, time.monotonic() + 10,
                       opener=lambda *a, **k: pytest.fail('must not redownload over existing cache'))
    assert target.read_bytes() == b'corruption'


def test_deadline_prevents_network_and_hardlinks_are_rejected(tmp_path):
    with pytest.raises(setup.SetupError, match='time limit'):
        setup.download(item(), tmp_path / 'blob', 0, opener=lambda *a, **k: pytest.fail())
    target = tmp_path / 'blob'
    target.write_bytes(b'checkpoint')
    (tmp_path / 'link').hardlink_to(target)
    with pytest.raises(setup.SetupError, match='single-link'):
        setup.digest_file(target, item())


def test_cache_lock_and_paths(tmp_path):
    with setup.locked(tmp_path / 'cache'):
        with pytest.raises(setup.SetupError, match='Another setup'):
            with setup.locked(tmp_path / 'cache'):
                pass
    (tmp_path / 'link').symlink_to(tmp_path / 'cache')
    with pytest.raises(setup.SetupError, match='canonical'):
        setup.canonical(tmp_path / 'link' / 'blob')
    with pytest.raises(setup.SetupError, match='disjoint'):
        setup.run(tmp_path, tmp_path / 'model', tmp_path / 'source')


def fixture_specs(tmp_path):
    data = b'checkpoint'
    source_data = b'print("frozen source")\n'
    entry = {'path': 'src/model.py', 'size': len(source_data), 'sha256': hashlib.sha256(source_data).hexdigest()}
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as out:
        member = tarfile.TarInfo('source-fixed/' + entry['path'])
        member.size = len(source_data)
        out.addfile(member, io.BytesIO(source_data))
    raw = archive.getvalue()
    checkpoint = {'repo': 'fixture/fixture', 'revision': 'fixed', 'prefix': 'inference',
                  'inference_bytes': len(data), 'files': [{k: v for k, v in item().items() if k != 'url'}]}
    source = {'revision': 'source-fixed', 'url': 'https://fixture.invalid/source', 'archive_size': len(raw),
              'archive_sha256': hashlib.sha256(raw).hexdigest(), 'top_level': 'source-fixed',
              'content_sha256': 'fixture-content', 'files': [entry]}
    cache = tmp_path / 'cache'
    cache.mkdir()
    (cache / item()['digest']).write_bytes(data)
    (cache / (source['archive_sha256'] + '.tar.gz')).write_bytes(raw)
    return (checkpoint, source), cache


def test_dry_run_has_no_side_effects_or_network(tmp_path):
    result = setup.run(tmp_path / 'cache', tmp_path / 'model', tmp_path / 'source')
    assert result['status'] == 'plan' and result['model_ready'] is False
    assert list(tmp_path.iterdir()) == []


def test_offline_install_atomic_idempotent_no_admission(tmp_path):
    specs, cache = fixture_specs(tmp_path)
    args = (cache, tmp_path / 'model', tmp_path / 'source')
    result = setup.run(*args, execute=True, offline=True, specs=specs)
    assert result['status'] == 'installed_not_validated' and result['model_ready'] is False
    assert (tmp_path / 'source/src/model.py').read_text() == 'print("frozen source")\n'
    assert (tmp_path / 'model/params/blob').read_bytes() == b'checkpoint'
    assert len(list(cache.iterdir())) == 3  # both cache files plus setup lock
    again = setup.run(*args, execute=True, offline=True, specs=specs)
    assert again['model_installation'] == 'already_verified'
    assert not list(tmp_path.glob('.*staging*'))
    (tmp_path / 'model/params/blob').write_bytes(b'corruption')
    with pytest.raises(setup.SetupError, match='Digest'):
        setup.run(*args, execute=True, offline=True, specs=specs)
    assert (tmp_path / 'model/params/blob').read_bytes() == b'corruption'


def test_failed_staging_cleanup_preserves_cache_and_target(tmp_path):
    specs, cache = fixture_specs(tmp_path)
    target = tmp_path / 'model'
    def broken(stage):
        (stage / 'partial').write_bytes(b'partial')
        raise setup.SetupError('broken extraction')
    with pytest.raises(setup.SetupError, match='broken extraction'):
        setup.install(target, [], {}, broken, time.monotonic() + 10)
    assert not target.exists() and not list(tmp_path.glob('.*staging*'))
    assert len(list(cache.iterdir())) == 2


@pytest.mark.parametrize('name,kind', [('source-fixed/../escape', tarfile.REGTYPE),
                                      ('source-fixed/src/model.py', tarfile.SYMTYPE),
                                      ('other/src/model.py', tarfile.REGTYPE)])
def test_source_archive_traversal_symlink_wrong_root(tmp_path, name, kind):
    specs, cache = fixture_specs(tmp_path)
    archive = tmp_path / 'malicious.tar.gz'
    with tarfile.open(archive, 'w:gz') as out:
        member = tarfile.TarInfo(name)
        member.type = kind
        member.linkname = '/tmp/escape'
        out.addfile(member)
    stage = tmp_path / 'stage'
    stage.mkdir()
    with pytest.raises(setup.SetupError):
        setup.extract_source(archive, stage, specs[1], time.monotonic() + 10)


def test_publish_never_overwrites_existing_empty_directory(tmp_path):
    src, dest = tmp_path / 'stage', tmp_path / 'existing'
    src.mkdir()
    dest.mkdir()
    with pytest.raises(FileExistsError):
        setup.publish(src, dest)
    assert src.exists() and dest.exists()


def test_download_uses_single_socket_reads_for_deadline_checks(tmp_path):
    class SingleReadResponse(Response):
        def read(self, size=-1):
            pytest.fail('Multi-read blocking call would weaken total deadline')
    setup.download(item(), tmp_path / 'blob', time.monotonic() + 10,
                   opener=lambda *a, **k: SingleReadResponse(b'checkpoint'))
