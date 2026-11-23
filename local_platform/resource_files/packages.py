"""Bounded resource ZIP interchange; imported bytes never confer execution proof."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import zipfile
import zlib

from fastapi import HTTPException
from pydantic import ValidationError

from ..resources.models import MetadataBundle
from ..resources.service import digest
from .service import CHUNK_BYTES, ResourceFileService

MAX_BLOBS = 4096
MAX_FILE_BYTES = 256 * 1024**2
MAX_TOTAL_BYTES = 1024**3
MAX_METADATA_BYTES = 8 * 1024**2
MAX_MANIFEST_BYTES = 10 * 1024**2
MAX_ARCHIVE_BYTES = 1024**3 + 16 * 1024**2
MAX_DIRECTORY_BYTES = 16 * 1024**2
SCHEMA_VERSION = 'resource-file-bundle.v1'
SHA256 = re.compile(r'[0-9a-f]{64}\Z')


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode('utf-8')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON object key')
        result[key] = value
    return result


def _no_constant(value):
    raise ValueError('Nonfinite JSON number')


def _declarations(metadata):
    """One size per digest across the entire immutable metadata dependency closure."""
    blobs = {}
    for version in metadata['versions']:
        if version['kind'] not in {'asset', 'adaptation'}:
            continue
        for file in version['data']['files']:
            sha, size = file['sha256'], file['size_bytes']
            if sha in blobs and blobs[sha] != size:
                raise HTTPException(422, '同一SHA-256不能声明不同文件长度')
            blobs[sha] = size
    if len(blobs) > MAX_BLOBS:
        raise HTTPException(413, '资源文件包超过4096个独立文件')
    if any(size > MAX_FILE_BYTES for size in blobs.values()) or sum(blobs.values()) > MAX_TOTAL_BYTES:
        raise HTTPException(413, '资源文件包上限：单文件256 MiB、独立文件合计1 GiB')
    return [{'sha256': sha, 'size_bytes': blobs[sha]} for sha in sorted(blobs)]


def _check_directory_size(stream):
    """Bound the directory allocation before ZipFile reads attacker-controlled sizes.

    The EOCD has at most a 64 KiB comment. ZIP64 directory sizes are also checked;
    ordinary ZIP64 local headers need no special handling here.
    """
    stream.seek(0, os.SEEK_END)
    end = stream.tell()
    stream.seek(max(0, end - 65557))
    tail = stream.read()
    offset = tail.rfind(b'PK\x05\x06')
    if offset < 0 or len(tail) - offset < 22:
        raise ValueError('Missing ZIP end record')
    _, disk, start_disk, disk_count, count, size, directory_offset, comment_size = struct.unpack_from('<4s4H2LH', tail, offset)
    if len(tail) - offset != 22 + comment_size or disk or start_disk or disk_count != count:
        raise ValueError('Invalid or multipart ZIP directory')
    end_offset = end - len(tail) + offset
    directory_end = end_offset
    if end_offset >= 20:
        stream.seek(end_offset - 20)
        locator = stream.read(20)
        if locator.startswith(b'PK\x06\x07'):
            _, zip64_disk, zip64_offset, disks = struct.unpack('<4sLQL', locator)
            if zip64_disk or disks != 1 or zip64_offset > end_offset - 76:
                raise ValueError('Invalid ZIP64 locator')
            stream.seek(zip64_offset)
            record = stream.read(56)
            if len(record) != 56:
                raise ValueError('Incomplete ZIP64 directory')
            signature, record_size, _, _, disk, start_disk, disk_count, count, size, directory_offset = struct.unpack('<4sQ2H2L4Q', record)
            if signature != b'PK\x06\x06' or record_size < 44 or disk or start_disk or disk_count != count:
                raise ValueError('Invalid or multipart ZIP64 directory')
            if zip64_offset + 12 + record_size != end_offset - 20:
                raise ValueError('Invalid ZIP64 end record length')
            directory_end = zip64_offset
    if count > MAX_BLOBS + 1 or size > MAX_DIRECTORY_BYTES:
        raise HTTPException(413, 'ZIP目录数量或大小超过资源文件包限制')
    if directory_offset + size != directory_end:
        raise ValueError('Invalid ZIP directory offset or size')
    # ZipFile ignores the EOCD count while building its member list. Count actual
    # central headers before construction, without allocating their names/comments.
    position, actual_count = directory_offset, 0
    while position < directory_end:
        stream.seek(position)
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b'PK\x01\x02':
            raise ValueError('Invalid ZIP central directory member')
        name_size, extra_size, comment_size, disk = struct.unpack_from('<4H', header, 28)
        position += 46 + name_size + extra_size + comment_size
        if disk or position > directory_end:
            raise ValueError('Invalid or multipart ZIP central directory member')
        actual_count += 1
        if actual_count > MAX_BLOBS + 1:
            raise HTTPException(413, '资源文件包ZIP条目过多')
    if actual_count != count:
        raise ValueError('ZIP directory member count mismatch')
    stream.seek(0)


def _stream_member(archive, info, destination, expected_size, expected_sha=None):
    count, crc, sha = 0, 0, hashlib.sha256()
    archive.fp.seek(info.header_offset)
    local_header = archive.fp.read(30)
    if len(local_header) != 30:
        raise ValueError('Truncated ZIP local header')
    flags, method = struct.unpack_from('<2H', local_header, 6)
    if flags != info.flag_bits or flags & 0x41 or method != info.compress_type:
        raise ValueError('ZIP local and central flags or compression disagree')

    def emit(chunk):
        nonlocal count, crc
        count += len(chunk)
        if count > expected_size:
            raise HTTPException(422, 'ZIP文件实际长度超过声明')
        sha.update(chunk)
        crc = zlib.crc32(chunk, crc)
        destination.write(chunk)

    # ZipFile.open checks local names, flags, header structure and overlapping ranges.
    # Its normal reader truncates output to the *declared* uncompressed length, so
    # stream the compressed range ourselves to detect a forged length/CRC prefix.
    with archive.open(info):
        remaining = info.compress_size
        decoder = zlib.decompressobj(-zlib.MAX_WBITS) if info.compress_type == zipfile.ZIP_DEFLATED else None
        while remaining:
            compressed = archive.fp.read(min(CHUNK_BYTES, remaining))
            if not compressed:
                raise ValueError('Truncated compressed member')
            remaining -= len(compressed)
            if decoder is None:
                emit(compressed)
                continue
            pending = compressed
            while pending:
                emit(decoder.decompress(pending, min(CHUNK_BYTES, expected_size - count + 1)))
                pending = decoder.unconsumed_tail
                if decoder.unused_data or (decoder.eof and remaining):
                    raise ValueError('Unexpected bytes after deflate stream')
        if decoder is not None and not decoder.eof:
            raise ValueError('Incomplete deflate stream')
    if count != expected_size or crc != info.CRC or (expected_sha is not None and sha.hexdigest() != expected_sha):
        raise HTTPException(422, 'ZIP文件实际长度、CRC或SHA-256与声明不一致')


class ResourcePackageService:
    def __init__(self, files: ResourceFileService):
        self.files = files

    def export(self, resource_id, version_id=None):
        temporary = self.files.gc.temporary_file('.package-export-')
        try:
            return self._export(resource_id, version_id, temporary)
        except BaseException:
            temporary.close()
            raise

    def _export(self, resource_id, version_id, temporary):
        metadata = self.files.resources.export(resource_id, version_id, max_bytes=MAX_METADATA_BYTES)
        blobs = _declarations(metadata)
        manifest = {'schema_version': SCHEMA_VERSION, 'metadata': metadata, 'blobs': blobs}
        manifest['sha256'] = digest(manifest)
        encoded = _json_bytes(manifest)
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise HTTPException(413, '资源文件包清单超过10 MiB')
        try:
            with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_STORED) as archive:
                archive.writestr(zipfile.ZipInfo('manifest.json'), encoded)
                for file in blobs:
                    info = zipfile.ZipInfo('blobs/' + file['sha256'])
                    info.file_size = file['size_bytes']
                    with self.files.open_verified(file) as source, archive.open(info, 'w') as target:
                        count, sha = 0, hashlib.sha256()
                        while chunk := source.read(CHUNK_BYTES):
                            count += len(chunk)
                            if count > file['size_bytes']:
                                raise HTTPException(409, '导出期间资源文件长度发生变化')
                            sha.update(chunk)
                            target.write(chunk)
                        if count != file['size_bytes'] or sha.hexdigest() != file['sha256']:
                            raise HTTPException(409, '导出期间资源文件内容发生变化')
            temporary.flush()
            if temporary.tell() > MAX_ARCHIVE_BYTES:
                raise HTTPException(413, '资源文件包超过归档大小上限')
            temporary.seek(0)
            return temporary
        except BaseException:
            temporary.close()
            raise

    def import_archive(self, file_like):
        # Copy from the supplied stream, never interpret its name as a storage path.
        # This also bounds non-seekable inputs before ZIP directory parsing.
        with self.files.gc.temporary_directory('.package-import-') as directory:
            try:
                with tempfile.TemporaryFile(dir=directory) as incoming:
                    count = 0
                    while chunk := file_like.read(CHUNK_BYTES):
                        count += len(chunk)
                        if count > MAX_ARCHIVE_BYTES:
                            raise HTTPException(413, '资源文件包超过1 GiB加16 MiB归档上限')
                        incoming.write(chunk)
                    incoming.flush()
                    _check_directory_size(incoming)
                    with zipfile.ZipFile(incoming) as archive:
                        return self._import_validated(archive, Path(directory))
            except (ValueError, TypeError, UnicodeError, RecursionError, ValidationError,
                    zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, RuntimeError,
                    NotImplementedError, zlib.error, struct.error) as exc:
                raise HTTPException(422, '资源文件包格式或完整性无效') from exc

    def _import_validated(self, archive, directory):
        entries = archive.infolist()
        if len(entries) > MAX_BLOBS + 1:
            raise HTTPException(413, '资源文件包ZIP条目过多')
        names = {}
        for info in entries:
            name = info.filename
            if (name in names or info.orig_filename != name or
                    (name != 'manifest.json' and not (name.startswith('blobs/') and SHA256.fullmatch(name[6:])))):
                raise HTTPException(422, 'ZIP含重复、越界或额外文件路径')
            mode = stat.S_IFMT(info.external_attr >> 16)
            if mode not in {0, stat.S_IFREG} or info.external_attr & 0x10 or info.flag_bits & 0x41:
                raise HTTPException(422, 'ZIP只允许未加密的普通文件')
            if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                raise HTTPException(422, 'ZIP只支持STORED或DEFLATED压缩')
            names[name] = info
        manifest_info = names.get('manifest.json')
        if manifest_info is None:
            raise HTTPException(422, '资源文件包缺少manifest.json')
        if manifest_info.file_size > MAX_MANIFEST_BYTES:
            raise HTTPException(413, '资源文件包清单超过10 MiB')
        # Bound decompression and independently validate the full member's CRC.
        buffer = io.BytesIO()
        _stream_member(archive, manifest_info, buffer, manifest_info.file_size)
        manifest = json.loads(buffer.getvalue().decode('utf-8'), object_pairs_hook=_unique_object,
                              parse_constant=_no_constant)
        if (not isinstance(manifest, dict) or set(manifest) != {'schema_version', 'metadata', 'blobs', 'sha256'}
                or manifest['schema_version'] != SCHEMA_VERSION or not isinstance(manifest['sha256'], str)
                or not SHA256.fullmatch(manifest['sha256'])):
            raise HTTPException(422, '资源文件包清单字段或版本无效')
        if digest({key: value for key, value in manifest.items() if key != 'sha256'}) != manifest['sha256']:
            raise HTTPException(409, '资源文件包清单摘要不一致')
        if len(_json_bytes(manifest['metadata'])) > MAX_METADATA_BYTES:
            raise HTTPException(413, '资源文件包元数据超过8 MiB')
        metadata = MetadataBundle.model_validate(manifest['metadata']).model_dump(mode='json')
        blobs = _declarations(metadata)
        # Exact equality enforces ordering, uniqueness, no unknown fields and closure completeness.
        # Explicit types avoid Python's bool/int equality accepting a boolean length.
        declared = manifest['blobs']
        if (not isinstance(declared, list) or any(not isinstance(item, dict) or
                type(item.get('size_bytes')) is not int for item in declared) or declared != blobs):
            raise HTTPException(422, '文件清单必须精确匹配全部依赖版本声明的独立文件')
        if set(names) != {'manifest.json', *('blobs/' + file['sha256'] for file in blobs)}:
            raise HTTPException(422, '资源文件包缺少文件或包含额外文件')
        for file in blobs:
            info = names['blobs/' + file['sha256']]
            if info.file_size != file['size_bytes']:
                raise HTTPException(422, 'ZIP文件长度与元数据声明不一致')
            with (directory / file['sha256']).open('xb') as staged:
                _stream_member(archive, info, staged, file['size_bytes'], file['sha256'])
                staged.flush()
                os.fsync(staged.fileno())

        domain_files = self.files.domain_files
        refs = {}
        for file in blobs:
            checksum = file["sha256"]
            if domain_files is not None:
                refs[checksum] = domain_files.stage_blob(directory / checksum, checksum, file["size_bytes"])
            else:
                self.files.gc.reserve_blob(directory / checksum, checksum)

        def publish():
            if domain_files is not None:
                with domain_files.store._transaction():
                    for checksum, ref in refs.items():
                        domain_files.bind(self.files.root / checksum, ref, "content", checksum)
                return
            # All bytes and ALL metadata conflicts have been checked before this callback.
            # SQLite can roll back; hard links already published on a later I/O failure may
            # remain as unreferenced content. Never overwrite a corrupt existing blob.
            for file in blobs:
                try:
                    os.link(directory / file['sha256'], self.files.root / file['sha256'])
                except FileExistsError:
                    with self.files.open_verified(file):
                        pass
            descriptor = os.open(self.files.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

        result = self.files.resources.import_bundle(metadata, publish=publish)
        return {**result, 'blob_count': len(blobs), 'byte_count': sum(file['size_bytes'] for file in blobs)}
