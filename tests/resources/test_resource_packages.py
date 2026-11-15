"""Resource packages preserve exact dependencies while treating ZIPs as untrusted input."""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
import warnings
import zipfile
import zlib

from fastapi import HTTPException
import pytest

from local_platform.resources.service import ResourceService
from local_platform.resources.service import digest, reference
from local_platform.resource_files.service import ResourceFileService
from local_platform.resource_files import packages
from local_platform.resource_files.packages import ResourcePackageService

XML = b'<mujoco><asset><mesh name="mesh" file="mesh.stl"/></asset></mujoco>'
MESH = b'local mesh bytes'


def declaration(path, data):
    return {'path': path, 'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data)}


def asset(files=None, name='Asset'):
    files = files if files is not None else {'scene.xml': XML, 'mesh.stl': MESH, 'copy.stl': MESH}
    return {'kind': 'asset', 'name': name, 'data': {'asset_type': 'object', 'format': 'mjcf',
            'entrypoint': next(iter(files), None),
            'files': [declaration(path, data) for path, data in files.items()]}}


@pytest.fixture
def services(tmp_path):
    opened = []
    for name in ('source', 'target'):
        resources = ResourceService(tmp_path / name)
        files = ResourceFileService(resources, tmp_path / name)
        opened.append(ResourcePackageService(files))
    try:
        yield opened
    finally:
        for service in opened:
            service.files.resources.close()


def save(service, spec=None, byte_values=(XML, MESH)):
    record = service.files.resources.create(spec or asset())
    for data in byte_values:
        (service.files.root / hashlib.sha256(data).hexdigest()).write_bytes(data)
    return record


def exported(service, record):
    with service.export(record['resource_id'], record['version_id']) as stream:
        assert stream.seekable()
        return stream.read()


def entries(payload):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return [(info.filename, archive.read(info)) for info in archive.infolist()]


def archive_bytes(items, compression=zipfile.ZIP_STORED):
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, 'w', compression=compression) as archive:
        warnings.simplefilter('ignore', UserWarning)
        for name, data in items:
            archive.writestr(name, data)
    return buffer.getvalue()


def alter_manifest(payload, change, *, sign=True):
    items = entries(payload)
    manifest = json.loads(items[0][1])
    change(manifest)
    if sign:
        manifest['sha256'] = digest({key: value for key, value in manifest.items() if key != 'sha256'})
    items[0] = ('manifest.json', json.dumps(manifest, ensure_ascii=False).encode())
    return archive_bytes(items)


def assert_rejected(service, payload, status=422, *, existing=0, saved_blobs=()):
    with pytest.raises(HTTPException) as error:
        service.import_archive(io.BytesIO(payload))
    assert error.value.status_code == status, error.value.detail
    assert service.files.resources.list()['total'] == existing
    assert sorted(path.name for path in service.files.root.iterdir()) == sorted(saved_blobs)


def test_roundtrip_dependency_closure_duplicate_sha_and_copy_preserve_identity(services):
    source, target = services
    resources = source.files.resources
    original = save(source)
    adaptation = resources.create({'kind': 'adaptation', 'name': 'Native', 'data': {
        'asset': reference(original), 'engine': 'mujoco', 'engine_version': '3.3',
        'entrypoint': 'native.xml', 'files': [declaration('native.xml', XML)]}})
    scene = resources.create({'kind': 'scene', 'name': 'Scene', 'data': {'objects': [{
        'node_id': 'cube', 'asset': reference(original), 'adaptation': reference(adaptation)}]}})
    task = resources.create({'kind': 'task', 'name': 'Task', 'data': {'scene': reference(scene),
        'template_id': 'portable', 'control_mode': 'joint_position', 'observation_mode': 'state',
        'success': {'rule': 'goal'}}})
    copied = resources.copy(task['resource_id'], 'Copied task', task['version_id'])
    source.files.check(original['resource_id'], original['version_id'])
    payload = exported(source, copied)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist())
        assert len(archive.infolist()) == 3
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['schema_version'] == 'resource-file-bundle.v1'
        assert manifest['metadata']['includes_files'] is False
        assert manifest['sha256'] == digest({k: v for k, v in manifest.items() if k != 'sha256'})
        assert manifest['blobs'] == sorted(manifest['blobs'], key=lambda item: item['sha256'])
    imported = target.import_archive(io.BytesIO(payload))
    assert imported['imported_versions'] == 5 and imported['existing_versions'] == 0
    assert imported['blob_count'] == 2 and imported['byte_count'] == len(XML) + len(MESH)
    assert imported['roots'] == [copied]
    assert imported['roots'][0]['executable'] is False
    assert target.files.resources.get(task['resource_id'])['data']['scene'] == reference(scene)
    assert target.files.resources.get(scene['resource_id'])['data']['objects'][0]['asset'] == reference(original)
    assert target.files.checks(original['resource_id'], original['version_id']) == {'items': []}
    assert target.files.status(original['resource_id'], original['version_id'])['complete'] is True
    for file in original['data']['files']:
        with target.files.open_verified(file) as content:
            assert hashlib.sha256(content.read()).hexdigest() == file['sha256']
    again = target.import_archive(io.BytesIO(payload))
    assert again['imported_versions'] == 0 and again['existing_versions'] == 5
    assert sorted(path.name for path in target.files.root.iterdir()) == sorted(item['sha256'] for item in manifest['blobs'])
    assert exported(target, copied) == payload


def test_deflated_archive_nonseekable_input_and_existing_metadata_repair(services):
    source, target = services
    record = save(source)
    target.files.resources.import_bundle(source.files.resources.export(record['resource_id']))
    payload = archive_bytes(entries(exported(source, record)), zipfile.ZIP_DEFLATED)
    class Stream:
        name = '/this/is/untrusted/and/unused.zip'
        def __init__(self):
            self.content = io.BytesIO(payload)
        def read(self, size):
            return self.content.read(min(size, 7))
    result = target.import_archive(Stream())
    assert result['existing_versions'] == 1 and result['imported_versions'] == 0
    assert target.files.status(record['resource_id'], record['version_id'])['complete'] is True


@pytest.mark.parametrize('problem', ['missing', 'corrupt', 'symlink'])
def test_export_fails_closed_and_removes_temporary_archive(services, tmp_path, problem):
    source, _ = services
    record = save(source)
    blob = source.files.root / hashlib.sha256(MESH).hexdigest()
    blob.unlink()
    if problem == 'corrupt':
        blob.write_bytes(b'x' * len(MESH))
    elif problem == 'symlink':
        outside = tmp_path / 'outside'; outside.write_bytes(MESH); blob.symlink_to(outside)
    with pytest.raises(HTTPException) as error:
        source.export(record['resource_id'], record['version_id'])
    assert error.value.status_code == 409
    assert not list(source.files.root.glob('.package-*'))


@pytest.mark.parametrize('change', ['wrong_bytes', 'missing_blob', 'extra_blob', 'duplicate_blob', 'missing_manifest', 'duplicate_manifest'])
def test_blob_integrity_and_exact_archive_membership(services, change):
    source, target = services
    items = entries(exported(source, save(source)))
    if change == 'wrong_bytes':
        items[1] = (items[1][0], b'x' * len(items[1][1]))
    elif change == 'missing_blob':
        items.pop()
    elif change == 'extra_blob':
        items.append(('blobs/' + 'a' * 64, b'extra'))
    elif change == 'duplicate_blob':
        items.append(items[1])
    elif change == 'missing_manifest':
        items.pop(0)
    else:
        items.append(items[0])
    assert_rejected(target, archive_bytes(items))


@pytest.mark.parametrize('name', ['../outside', '/absolute', 'blobs/../outside', 'blobs\\bad',
                                'blobs/' + 'A' * 64, 'blobs/', 'evidence.json', 'manifest.json\x00suffix'])
def test_archive_path_allowlist(services, name):
    source, target = services
    items = entries(exported(source, save(source)))
    # zipfile truncates NUL paths on creation; mutate the equal-length local and central names.
    if '\x00' in name:
        payload = archive_bytes(items).replace(b'manifest.json', b'manifest\x00json')
    else:
        payload = archive_bytes([*items, (name, b'bad')])
    assert_rejected(target, payload)


@pytest.mark.parametrize('mode', [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR, stat.S_IFSOCK])
def test_special_archive_members(services, mode):
    source, target = services
    items = entries(exported(source, save(source)))
    info = zipfile.ZipInfo(items[1][0]); info.create_system = 3; info.external_attr = (mode | 0o600) << 16
    items[1] = (info, items[1][1])
    assert_rejected(target, archive_bytes(items))


@pytest.mark.parametrize('problem', ['encryption', 'local_encryption', 'local_compression', 'bzip2', 'crc', 'truncated', 'not_zip'])
def test_unsupported_or_damaged_archives(services, problem):
    source, target = services
    payload = exported(source, save(source))
    if problem in {'encryption', 'local_encryption', 'local_compression'}:
        data = bytearray(payload)
        local = data.index(b'PK\x03\x04'); central = data.index(b'PK\x01\x02')
        if problem == 'local_compression':
            struct.pack_into('<H', data, local + 8, zipfile.ZIP_BZIP2)
        else:
            struct.pack_into('<H', data, local + 6, 1)
            if problem == 'encryption':
                struct.pack_into('<H', data, central + 8, 1)
        payload = bytes(data)
    elif problem == 'bzip2':
        payload = archive_bytes(entries(payload), zipfile.ZIP_BZIP2)
    elif problem == 'crc':
        data = bytearray(payload)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            info = archive.infolist()[1]
            start = info.header_offset + 30 + len(info.filename)
        data[start] ^= 1
        payload = bytes(data)
    elif problem == 'truncated':
        payload = payload[:-9]
    else:
        payload = b'not a zip'
    assert_rejected(target, payload)


@pytest.mark.parametrize('document', [b'\xff', b'{', b'{"schema_version":1,"schema_version":1}',
                                    b'{"value":NaN}', b'{"value":Infinity}', b'{"value":1e999}',
                                    b'{"value":"\\ud800"}'])
def test_malformed_utf8_json_and_ambiguous_numbers(services, document):
    _, target = services
    assert_rejected(target, archive_bytes([('manifest.json', document)]))


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'wrong_size', 'boolean_size', 'extra', 'order', 'proof'])
def test_manifest_must_exactly_match_metadata_declarations(services, change):
    source, target = services
    payload = exported(source, save(source))
    def edit(manifest):
        if change == 'missing':
            manifest['blobs'].pop()
        elif change == 'duplicate':
            manifest['blobs'].append(manifest['blobs'][0])
        elif change == 'wrong_size':
            manifest['blobs'][0]['size_bytes'] += 1
        elif change == 'boolean_size':
            manifest['blobs'][0]['size_bytes'] = True
        elif change == 'extra':
            manifest['blobs'][0]['url'] = 'file:///etc/passwd'
        elif change == 'order':
            manifest['blobs'].reverse()
        else:
            manifest['native_execution'] = True
    assert_rejected(target, alter_manifest(payload, edit))


@pytest.mark.parametrize('level', ['manifest', 'metadata', 'content'])
def test_digests_at_every_level(services, level):
    source, target = services
    payload = exported(source, save(source))
    def edit(manifest):
        manifest['metadata']['versions'][0]['name'] = 'Tampered'
        if level == 'content':
            metadata = manifest['metadata']
            metadata['sha256'] = digest({k: v for k, v in metadata.items() if k != 'sha256'})
    assert_rejected(target, alter_manifest(payload, edit, sign=level != 'manifest'), 409)


@pytest.mark.parametrize('limit', ['MAX_FILE_BYTES', 'MAX_TOTAL_BYTES', 'MAX_BLOBS', 'MAX_METADATA_BYTES',
                                  'MAX_MANIFEST_BYTES', 'MAX_ARCHIVE_BYTES', 'MAX_DIRECTORY_BYTES'])
def test_limits_before_any_publication(services, monkeypatch, limit):
    source, target = services
    record = save(source)
    payload = exported(source, record)
    monkeypatch.setattr(packages, limit, 1)
    assert_rejected(target, payload, 413)
    if limit != 'MAX_DIRECTORY_BYTES':
        with pytest.raises(HTTPException) as error:
            exported(source, record)
        assert error.value.status_code == 413
        assert not list(source.files.root.glob('.package-*'))


def test_declared_zip_bomb_is_rejected_without_unbounded_decompression(services, monkeypatch):
    source, target = services
    record = save(source, asset({'data.bin': b'a' * 20000}), (b'a' * 20000,))
    payload = archive_bytes(entries(exported(source, record)), zipfile.ZIP_DEFLATED)
    monkeypatch.setattr(packages, 'MAX_FILE_BYTES', 1000)
    assert_rejected(target, payload, 413)


def test_forged_directory_count_is_bounded_before_zipfile_allocates_entries(services, monkeypatch):
    source, target = services
    items = entries(exported(source, save(source)))
    payload = bytearray(archive_bytes([*items, items[1]]))
    end = payload.rfind(b'PK\x05\x06')
    struct.pack_into('<2H', payload, end + 8, 1, 1)
    monkeypatch.setattr(packages, 'MAX_BLOBS', 2)
    def must_not_construct(*args, **kwargs):
        raise AssertionError('Unbounded ZIP directory reached ZipFile')
    monkeypatch.setattr(packages.zipfile, 'ZipFile', must_not_construct)
    assert_rejected(target, bytes(payload), 413)


def test_zip64_end_records_and_local_headers_are_supported(services):
    source, target = services
    items = entries(exported(source, save(source)))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, data in items:
            with archive.open(name, 'w', force_zip64=True) as member:
                member.write(data)
    payload = buffer.getvalue()
    end = payload.rfind(b'PK\x05\x06')
    _, disk, start_disk, disk_count, count, size, directory_offset, comment_size = struct.unpack_from('<4s4H2LH', payload, end)
    zip64 = struct.pack('<4sQ2H2L4Q', b'PK\x06\x06', 44, 45, 45, disk, start_disk,
                        disk_count, count, size, directory_offset)
    locator = struct.pack('<4sLQL', b'PK\x06\x07', 0, end, 1)
    standard = struct.pack('<4s4H2LH', b'PK\x05\x06', 0, 0, 65535, 65535, 2**32-1, 2**32-1, comment_size)
    result = target.import_archive(io.BytesIO(payload[:end] + zip64 + locator + standard))
    assert result['imported_versions'] == 1 and result['blob_count'] == 2


@pytest.mark.parametrize('compression', [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_forged_length_and_prefix_crc_cannot_hide_extra_decompressed_bytes(services, compression):
    source, target = services
    prefix = b'prefix'
    record = save(source, asset({'data.bin': prefix}), (prefix,))
    items = entries(exported(source, record))
    items[1] = (items[1][0], prefix + b'X' * 20000)
    payload = bytearray(archive_bytes(items, compression))
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        info = archive.infolist()[1]
    local = info.header_offset
    central = payload.index(b'PK\x01\x02', payload.index(b'PK\x01\x02') + 4)
    for start, crc_offset, size_offset in ((local, 14, 22), (central, 16, 24)):
        struct.pack_into('<L', payload, start + crc_offset, zlib.crc32(prefix))
        struct.pack_into('<L', payload, start + size_offset, len(prefix))
    assert_rejected(target, bytes(payload))


def test_same_sha_with_different_declared_lengths_is_rejected(services):
    source, _ = services
    spec = asset(); spec['data']['files'][2]['size_bytes'] += 1
    record = save(source, spec)
    with pytest.raises(HTTPException) as error:
        source.export(record['resource_id'], record['version_id'])
    assert error.value.status_code == 422


def test_metadata_conflict_after_new_dependency_inserts_rolls_back_before_linking(services):
    source, target = services
    first = save(source)
    second = save(source, asset({'other.bin': b'other'}, 'Other'), (b'other',))
    scene = source.files.resources.create({'kind': 'scene', 'name': 'Scene', 'data': {'objects': [
        {'node_id': 'first', 'asset': reference(first)}, {'node_id': 'second', 'asset': reference(second)}]}})
    existing = source.files.resources.export(second['resource_id'])
    existing['versions'][0]['created_at'] = 'conflicting identity'
    existing['sha256'] = digest({key: value for key, value in existing.items() if key != 'sha256'})
    target.files.resources.import_bundle(existing)
    assert_rejected(target, exported(source, scene), 409, existing=1)
    assert target.files.resources.repository.by_version(first['version_id']) is None


@pytest.mark.parametrize('problem', ['corrupt', 'symlink', 'directory'])
def test_existing_bad_blob_is_preserved_and_metadata_rolls_back(services, tmp_path, problem):
    source, target = services
    record = save(source, asset({'only.bin': MESH}), (MESH,))
    sha = hashlib.sha256(MESH).hexdigest(); blob = target.files.root / sha
    if problem == 'corrupt':
        blob.write_bytes(b'x' * len(MESH))
    elif problem == 'symlink':
        outside = tmp_path / 'outside'; outside.write_bytes(MESH); blob.symlink_to(outside)
    else:
        blob.mkdir()
    assert_rejected(target, exported(source, record), 409, saved_blobs=(sha,))
    if problem == 'corrupt':
        assert blob.read_bytes() == b'x' * len(MESH)
    elif problem == 'symlink':
        assert blob.is_symlink()
    else:
        assert blob.is_dir()


def test_publication_io_failure_rolls_back_metadata_and_may_leave_unreferenced_blob(services, monkeypatch):
    source, target = services
    record = save(source)
    payload = exported(source, record)
    original = os.link
    linked = []
    def failing_link(src, dst):
        if linked:
            raise OSError('storage failure')
        original(src, dst)
        linked.append(Path(dst))
    monkeypatch.setattr(os, 'link', failing_link)
    with pytest.raises(OSError, match='storage failure'):
        target.import_archive(io.BytesIO(payload))
    assert target.files.resources.list()['total'] == 0
    assert list(target.files.root.iterdir()) == linked
    assert hashlib.sha256(linked[0].read_bytes()).hexdigest() == linked[0].name


def test_missing_dependency_metadata_never_publishes_valid_blobs(services):
    source, target = services
    record = save(source)
    copy = source.files.resources.copy(record['resource_id'], 'Copy')
    payload = exported(source, copy)
    def edit(manifest):
        metadata = manifest['metadata']
        metadata['versions'] = [item for item in metadata['versions'] if item['version_id'] == copy['version_id']]
        metadata['sha256'] = digest({key: value for key, value in metadata.items() if key != 'sha256'})
    assert_rejected(target, alter_manifest(payload, edit), 409)
