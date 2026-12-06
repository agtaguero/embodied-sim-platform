"""Bounded, descriptor-relative reads of a catalog model's visual dependencies."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import io
import json
import os
from pathlib import PurePosixPath
import posixpath
import re
import shlex
import stat
import struct
from urllib.parse import urlencode
import xml.etree.ElementTree as ET
import zipfile

from fastapi import HTTPException

from .catalog import FILE_FORMATS
from .model_xml import MODEL_XML_BYTES, collada_images

MAX_FILE = 32 * 1024**2
MAX_BUNDLE = 128 * 1024**2
MAX_FILES = 512
_CERAMIC_TEXTURE = 'textures/ceramic.png'
_PUBLISHED_CERAMIC = '__robosuite__/' + _CERAMIC_TEXTURE
_WAVEFRONT_REFERENCE = re.compile(
    rb'(?:\A|[\r\n])[ \t]*(mtllib|(?i:map_[^\s#]*|bump|norm|disp))[ \t]+([^\r\n]*)')


def checked_path(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or '\\' in value or any(p in {'..', '.'} for p in value.split('/')):
        raise ValueError('资产文件路径不在固定资源范围内')
    if path.suffix.lower() not in FILE_FORMATS:
        raise ValueError('文件类型不属于视觉资产')
    return path


@contextmanager
def _open_file(root, relative):
    parts = checked_path(relative).parts
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        with os.fdopen(fd, 'rb') as stream:
            yield stream
    finally:
        os.close(descriptor)


def _file_stamp(stream):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
        raise ValueError('视觉预览只读取不超过 32 MiB 的普通文件')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_file(root, relative, *, stamps=None):
    with _open_file(root, relative) as stream:
        before = _file_stamp(stream)
        raw = stream.read(MAX_FILE + 1)
        if len(raw) != before[2] or _file_stamp(stream) != before:
            raise ValueError('读取期间资产文件已变化')
        if stamps is not None:
            stamps[relative] = before
        return raw


def dependency(entry, value, directory=''):
    if not value or ':' in value or value.startswith('/') or '\\' in value:
        raise ValueError('视觉依赖必须为安装资产内的相对路径：' + value[:120])
    path = posixpath.normpath(posixpath.join(posixpath.dirname(entry), directory, value))
    checked_path(path)
    return path


def xml_document(raw):
    if len(raw) > MODEL_XML_BYTES or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('模型 XML 超限或包含外部实体')
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError('模型 XML 格式无效：' + str(exc)) from exc


def xml_dependencies(entry, document, texture_aliases=None):
    compiler = document.find('compiler')
    settings = compiler.attrib if compiler is not None else {}
    result = []
    for element in document.iter():
        value = element.get('file') or element.get('filename')
        if not value:
            continue
        directory = settings.get('meshdir', '') if element.tag == 'mesh' else settings.get('texturedir', '') if element.tag == 'texture' else ''
        if (texture_aliases is not None and element.tag == 'texture' and value.startswith('/')
                and value.endswith('/robosuite/models/assets/' + _CERAMIC_TEXTURE)
                and '..' not in PurePosixPath(value).parts):
            # Some upstream MJCFs recorded the author's absolute installation path.
            # Only the named component in the publisher's own robosuite is opened.
            target = _PUBLISHED_CERAMIC
            texture_aliases[value] = target
        elif value.startswith('package://'):
            package, _, suffix = value.removeprefix('package://').partition('/')
            ancestors = list(PurePosixPath(entry).parents)
            parent = next((p for p in ancestors if p.name == package), None)
            if parent is None:
                raise ValueError('URDF package 引用未在当前资产包中解析：' + package)
            target = (parent / suffix).as_posix()
            checked_path(target)
        else:
            target = dependency(entry, value, directory)
        result.append(target)
    return result


def wavefront_dependencies(entry, raw):
    for match in _WAVEFRONT_REFERENCE.finditer(raw):
        # Tokenize losslessly so comments may use an unrelated encoding. Only
        # filenames enter the UTF-8 resource namespace and its path checks.
        arguments = shlex.split(match[2].decode('latin-1'), comments=True)
        filenames = arguments if match[1] == b'mtllib' else arguments[-1:]
        for name in filenames:
            yield dependency(entry, name.encode('latin-1').decode('utf-8'))


def snapshot_files(bundle):
    return [{key: row[key] for key in ('path', 'size_bytes', 'sha256')}
            for row in sorted(bundle['files'], key=lambda row: row['path'])]


def visual_bundle(root, asset, base_url, *, obj_materials=None, contents=None, robosuite_assets=None):
    if obj_materials is None:
        # MuJoCo takes mesh materials from MJCF/URDF. A standalone Wavefront
        # preview instead needs the MTL and texture files declared by the OBJ.
        obj_materials = PurePosixPath(asset['path']).suffix.lower() not in {'.xml', '.urdf'}
    files, pending, total = {}, [asset['path']], 0
    texture_aliases = {} if robosuite_assets is not None else None
    stamps = {} if contents is not None else None
    while pending:
        entry = pending.pop()
        if entry in files:
            continue
        if len(files) >= MAX_FILES:
            raise ValueError('模型依赖超过 512 个文件')
        file_root, name = root, entry
        if entry == _PUBLISHED_CERAMIC and texture_aliases:
            if (root / '__robosuite__').exists():
                raise ValueError('官方资产包与 robosuite 组件路径冲突')
            file_root, name = robosuite_assets, _CERAMIC_TEXTURE
        raw = read_file(file_root, name, stamps=stamps.setdefault(file_root, {}) if stamps is not None else None)
        total += len(raw)
        if total > MAX_BUNDLE:
            raise ValueError('模型视觉依赖超过 128 MiB')
        suffix = PurePosixPath(entry).suffix.lower()
        refs = []
        if suffix in {'.xml', '.urdf'}:
            refs = xml_dependencies(entry, xml_document(raw), texture_aliases)
        elif suffix == '.dae':
            refs.extend(dependency(entry, image) for image in collada_images(raw))
        elif obj_materials and suffix in {'.obj', '.mtl'}:
            refs.extend(wavefront_dependencies(entry, raw))
        elif suffix == '.glb':
            if len(raw) < 20 or raw[:4] != b'glTF' or struct.unpack_from('<I', raw, 4)[0] != 2:
                raise ValueError('GLB 文件头无效')
            length = struct.unpack_from('<I', raw, 12)[0]
            if struct.unpack_from('<I', raw, 8)[0] != len(raw) or raw[16:20] != b'JSON' or 20 + length > len(raw):
                raise ValueError('GLB 声明长度或 JSON chunk 无效')
            document = json.loads(raw[20:20 + length])
            if not isinstance(document, dict) or any(
                not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
                for rows in (document.get(field, []) for field in ('buffers', 'images', 'nodes', 'animations', 'accessors'))
            ):
                raise ValueError('GLB JSON 模型记录无效')
            for item in document.get('buffers', []) + document.get('images', []):
                if 'uri' in item and not isinstance(item['uri'], str):
                    raise ValueError('GLB 视觉依赖 URI 无效')
                if item.get('uri'):
                    refs.append(dependency(entry, item['uri']))
            if document.get('animations') or len(document.get('nodes', [])) > 8192:
                raise ValueError('当前只读预览不加载动画或超过 8192 个节点的 GLB')
            counts = [item.get('count') for item in document.get('accessors', [])]
            if any(type(n) is not int or n < 0 for n in counts) or sum(counts) > 4000000:
                raise ValueError('GLB accessor 超过预览预算')
        elif suffix == '.usdz':
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                infos = archive.infolist()
                if len(infos) > 512 or sum(i.file_size for i in infos) > MAX_BUNDLE:
                    raise ValueError('USDZ 解包文件数量或体积超过预览预算')
                if any(i.file_size > MAX_FILE or i.flag_bits & 1 or
                       i.filename.startswith('/') or '..' in PurePosixPath(i.filename).parts for i in infos):
                    raise ValueError('USDZ 包含超限、加密或越界文件')
        sha = hashlib.sha256(raw).hexdigest()
        files[entry] = {'path': entry, 'size_bytes': len(raw), 'sha256': sha,
                        'url': base_url + '?' + urlencode({'path': entry, 'sha256': sha})}
        if contents is not None:
            contents[entry] = raw
        pending.extend(refs)
    if stamps is not None:
        for file_root, entries in stamps.items():
            for entry, expected in entries.items():
                with _open_file(file_root, entry) as stream:
                    if _file_stamp(stream) != expected:
                        raise HTTPException(409, '官方资产在读取期间变化，请重新检查引用')
    return {'entrypoint': asset['path'], 'format': asset['format'], 'files': list(files.values()),
            'total_bytes': total, 'scope': 'file_visual_geometry',
            **({'texture_aliases': texture_aliases} if texture_aliases else {}),
            'limitations': ['展示实际文件的静态视觉几何；机器人关节为文件零位，未执行任务 reset 或物理仿真',
                            '预览不授予原生执行资格；任务中的物体选择、缩放和初态以原生运行结果为准']}


def file_error(exc):
    from local_platform.execution_errors import VersionReadUnavailable
    if isinstance(exc, VersionReadUnavailable):
        return HTTPException(503, '模型文件暂不可读', headers={'Retry-After': '2'})
    if isinstance(exc, HTTPException):
        return exc
    return HTTPException(422, '实际文件暂不能预览：' + str(exc)[:350])
