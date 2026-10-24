import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_platform.generation import source_downloads as transfer


@pytest.fixture
def setup(tmp_path):
    data = bytes(range(256))*32
    source = {'id':'official-unit', 'url':'https://fixed.invalid/source.hdf5', 'size_bytes':len(data),
              'sha256':hashlib.sha256(data).hexdigest()}
    state = {}
    budget = transfer.TransferBudget(tmp_path,tmp_path/'budget.json',state,max_network_bytes=10*len(data),
        minimum_free_bytes=0,other_reserved_bytes=0,output_reserved_bytes=0,remaining_sources={source['id']:len(data)})
    return tmp_path, data, source, budget


def response(source, data, request, *, etag='fixed', truncate=None, ignored=False):
    start,end=map(int,request.get_header('Range').removeprefix('bytes=').split('-'))
    body=data[start:end+1]
    if truncate is not None:body=body[:truncate]
    result=io.BytesIO(body)
    result.status=200 if ignored else 206
    result.headers={'Content-Range':f'bytes {start}-{end}/{source["size_bytes"]}', 'ETag':etag}
    return result


def test_truncated_range_resumes_without_repeating_received_bytes(setup):
    root,data,source,budget=setup;starts=[]
    def opener(request,timeout):
        starts.append(request.get_header('Range'))
        return response(source,data,request,truncate=123 if len(starts)==1 else None)
    path=transfer.download(source,root,budget,opener=opener)
    assert starts==[f'bytes=0-{len(data)-1}',f'bytes=123-{len(data)-1}']
    assert path.read_bytes()==data and not (root/'official-unit.partial').exists()
    state=json.loads((root/'official-unit.progress.json').read_text())
    assert state['status']=='verified' and state['bytes']==len(data)
    assert budget.state['network_received_bytes']==len(data)


def test_resume_across_invocations_preserves_partial_and_etag(setup):
    root,data,source,budget=setup
    def truncated(request,timeout):return response(source,data,request,truncate=64)
    with pytest.raises(ValueError,match='budget'):
        transfer.download(source,root,budget,max_requests=1,opener=truncated)
    partial=root/'official-unit.partial';assert partial.read_bytes()==data[:64]
    seen=[]
    def resumed(request,timeout):
        seen.append(dict(request.header_items()))
        return response(source,data,request)
    result=transfer.download(source,root,budget,max_requests=8,opener=resumed)
    assert result.read_bytes()==data and seen[0]['Range'].startswith('bytes=64-')
    assert seen[0]['If-range']=='fixed'


def test_modified_checkpoint_prefix_is_preserved_and_rejected(setup):
    root,data,source,budget=setup
    with pytest.raises(ValueError,match='budget'):
        transfer.download(source,root,budget,max_requests=1,opener=lambda request,timeout:response(source,data,request,truncate=64))
    part=root/'official-unit.partial';part.write_bytes(b'x'+data[1:64])
    with pytest.raises(ValueError,match='prefix changed'):
        transfer.download(source,root,budget,opener=lambda *_:pytest.fail('must not access network'))
    assert part.read_bytes()==b'x'+data[1:64] and not (root/'official-unit.hdf5').exists()


def test_changed_etag_refuses_append_and_never_publishes(setup):
    root,data,source,budget=setup
    with pytest.raises(ValueError,match='budget'):
        transfer.download(source,root,budget,max_requests=1,opener=lambda request,timeout:response(source,data,request,truncate=64))
    with pytest.raises(ValueError,match='ETag'):
        transfer.download(source,root,budget,opener=lambda request,timeout:response(source,data,request,etag='changed'))
    assert (root/'official-unit.partial').read_bytes()==data[:64]
    assert not (root/'official-unit.hdf5').exists()


def test_uncheckpointed_crash_tail_needs_complete_sha_before_publish(setup):
    root,data,source,budget=setup
    with pytest.raises(ValueError,match='budget'):
        transfer.download(source,root,budget,max_requests=1,opener=lambda request,timeout:response(source,data,request,truncate=64))
    with (root/'official-unit.partial').open('ab') as stream:stream.write(data[64:128])
    calls=[]
    def opener(request,timeout):calls.append(request.get_header('Range'));return response(source,data,request)
    assert transfer.download(source,root,budget,opener=opener).read_bytes()==data
    assert calls[0].startswith('bytes=128-')
    assert json.loads((root/'official-unit.progress.json').read_text())['recovered_uncommitted_bytes']==64


def test_bad_complete_sha_is_not_installed_and_valid_existing_cache_is_never_overwritten(setup):
    root,data,source,budget=setup
    wrong=bytes(len(data))
    with pytest.raises(ValueError,match='checksum differs'):
        transfer.download(source,root,budget,opener=lambda request,timeout:response(source,wrong,request))
    assert (root/'official-unit.partial').read_bytes()==wrong
    assert not (root/'official-unit.hdf5').exists()
    archive=root/'official-unit.hdf5';archive.write_bytes(b'user-data')
    with pytest.raises(ValueError):transfer.download(source,root,budget)
    assert archive.read_bytes()==b'user-data'


def test_network_and_disk_reservations_block_before_http(setup,monkeypatch):
    root,data,source,budget=setup;budget.max_network_bytes=1
    with pytest.raises(ValueError,match='network budget'):
        transfer.download(source,root,budget,opener=lambda *_:pytest.fail('network must not run'))
    budget.max_network_bytes=100000;budget.minimum_free_bytes=100
    monkeypatch.setattr(transfer.shutil,'disk_usage',lambda _:SimpleNamespace(free=99))
    with pytest.raises(ValueError,match='free-space'):
        transfer.download(source,root,budget,opener=lambda *_:pytest.fail('network must not run'))


def test_ignored_range_and_symlink_escape_never_publish(setup):
    root,data,source,budget=setup
    with pytest.raises(ValueError,match='exact byte range'):
        transfer.download(source,root,budget,opener=lambda request,timeout:response(source,data,request,ignored=True))
    assert not (root/'official-unit.hdf5').exists()
    (root/'linked').symlink_to(root,target_is_directory=True)
    with pytest.raises(ValueError,match='symlink'):transfer.ordinary_directory(root,'linked/escape')
    with pytest.raises(ValueError,match='within'):transfer.ordinary_directory(root,'../escape')


def test_lock_does_not_adopt_another_live_preparation(setup):
    root,data,source,budget=setup
    with transfer.exclusive(root/'official-unit.lock'):
        with pytest.raises(ValueError,match='Another source'):
            transfer.download(source,root,budget)
