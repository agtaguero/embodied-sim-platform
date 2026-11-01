"""Bounded document/dependency evidence; never native-load or conformance evidence."""
from __future__ import annotations

import json
import math
from pathlib import PurePosixPath
import re
import struct
import xml.etree.ElementTree as ET

MAX_DOCUMENT = 8 * 1024**2
MAX_XML_BYTES = 32 * 1024**2
MAX_XML_DOCUMENTS = 64
MAX_ELEMENTS = 100000
MAX_DEPTH = 64
MAX_DEPENDENCIES = 1024
MAX_PATH = 512
MAX_DECLARATIONS = 256
MAX_DECLARATION_TEXT = 512
MAX_RETURN_TEXT = 64 * 1024


def _package_path(value):
    if (not isinstance(value, str) or not value or len(value) > MAX_PATH
            or value != value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or any(c in value for c in ('\\', ':', '%', '?', '#'))):
        raise ValueError("依赖必须是最多512字符的包内相对路径；不解析URL、URI或转义路径")
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or str(path) != value
            or any(part.startswith('.') for part in path.parts)):
        raise ValueError("依赖路径越界或不是规范路径：" + value[:120])
    return path


def local_dependency(base, value):
    target = str(_package_path(base).parent / _package_path(value))
    _package_path(target)
    return target


def _asset_directory(value):
    """Allow MuJoCo's optional trailing slash without relaxing file path rules."""
    if value in ('', '.', './'):
        return ''
    if len(value) > MAX_PATH:
        raise ValueError("compiler资产目录长度超过512字符上限")
    return str(_package_path(value[:-1] if value.endswith('/') else value))


def _file_size(name, files):
    if name not in files:
        raise ValueError("缺少依赖：" + name[:MAX_PATH])
    value = files[name].get('size_bytes')
    if type(value) is not int or value < 0:
        raise ValueError("文件长度元数据无效")
    return value


class _Declarations:
    """One shared output budget, including declarations from every include."""

    def __init__(self):
        self.remaining = MAX_DECLARATIONS
        self.text_remaining = MAX_RETURN_TEXT
        self.truncated = False

    def text(self, value):
        if value is None:
            return None
        limit = min(MAX_DECLARATION_TEXT, self.text_remaining)
        result = value[:limit]
        self.text_remaining -= len(result)
        self.truncated |= len(result) != len(value)
        return result

    def attrs(self, node):
        items = list(node.attrib.items())
        self.truncated |= len(items) > 32
        return {self.text(key): self.text(value) for key, value in items[:32]}

    def sample(self, values, convert):
        selected = values[:self.remaining]
        self.remaining -= len(selected)
        self.truncated |= len(selected) != len(values)
        return [convert(value) for value in selected]


def _urdf_properties(root, name, summary):
    links = [node.get('name') for node in root.findall('link')]
    joints = root.findall('joint')
    if not links or any(not value or not value.strip() for value in links) or len(links) != len(set(links)):
        raise ValueError("URDF需要名称唯一且非空的link")
    names = [node.get('name') for node in joints]
    if any(not value or not value.strip() for value in names) or len(names) != len(set(names)):
        raise ValueError("URDF joint名称必须唯一且非空")
    link_names, children, graph = set(links), set(), {link: [] for link in links}
    for joint in joints:
        if joint.get('type') not in {'revolute', 'continuous', 'prismatic', 'fixed', 'floating', 'planar'}:
            raise ValueError("URDF joint.type无效")
        bindings = []
        for relation in ('parent', 'child'):
            matches = joint.findall(relation)
            if len(matches) != 1 or matches[0].get('link') not in link_names:
                raise ValueError("URDF joint必须引用唯一且已有的parent/child link")
            bindings.append(matches[0].get('link'))
        parent, child = bindings
        if parent == child or child in children:
            raise ValueError("URDF link不能自连接或具有多个parent")
        children.add(child)
        graph[parent].append(child)
    roots = link_names - children
    reached, pending = set(), list(roots)
    while pending:
        link = pending.pop()
        if link in reached:
            raise ValueError("URDF link关系含循环")
        reached.add(link)
        pending.extend(graph[link])
    if len(roots) != 1 or reached != link_names:
        raise ValueError("URDF link关系必须构成单根无环树")

    def joint_properties(joint):
        limit = joint.find('limit')
        return {'name': summary.text(joint.get('name')), 'type': joint.get('type'),
                'limit': summary.attrs(limit) if limit is not None else None}

    masses = root.findall('.//mass')
    return {'document': name, 'link_count': len(links), 'joint_count': len(joints),
            'links': summary.sample(links, summary.text),
            'joints': summary.sample(joints, joint_properties),
            'visual_count': len(root.findall('.//visual')),
            'collision_count': len(root.findall('.//collision')),
            'inertial_declaration_count': len(masses),
            'inertial_declarations': summary.sample(masses, summary.attrs)}


def inspect_xml(entrypoint, files, reader, format):
    visited, visiting, dependencies, properties = set(), set(), [], []
    assets = []
    compiler = {'meshdir': '', 'texturedir': '', 'strippath': False}
    read_directories = {'assetdir': '', 'meshdir': '', 'texturedir': ''}
    summary = _Declarations()
    total_bytes = total_elements = 0

    def visit(name, depth=0, insertion_depth=0):
        nonlocal total_bytes, total_elements
        if depth > 32 or name in visiting:
            raise ValueError("XML include循环或深度超过32")
        if name in visited:
            raise ValueError("MJCF同一文件不能被重复include")
        if len(visited) + len(visiting) >= MAX_XML_DOCUMENTS:
            raise ValueError("XML文档数量超过检查上限")
        visiting.add(name)
        if _file_size(name, files) > MAX_DOCUMENT:
            raise ValueError("单个XML超过8 MiB检查上限")
        with reader(name) as stream:
            raw = stream.read(MAX_DOCUMENT + 1)
        total_bytes += len(raw)
        if len(raw) > MAX_DOCUMENT or total_bytes > MAX_XML_BYTES:
            raise ValueError("XML字节数超过单文件或累计检查上限")
        if len(raw) != _file_size(name, files):
            raise ValueError("XML实际长度与文件元数据不符")
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeError as exc:
            raise ValueError("XML检查仅接受UTF-8编码") from exc
        if '\0' in text or re.search(r'<!\s*(DOCTYPE|ENTITY)', text, re.I):
            raise ValueError("XML含不支持的DOCTYPE/ENTITY或空字符")
        encoding = re.search(r'^\s*<\?xml[^>]*encoding\s*=\s*[\"\']([^\"\']+)', text, re.I)
        if encoding and encoding[1].lower() not in ('utf-8', 'utf8', 'ascii', 'us-ascii'):
            raise ValueError("XML检查仅接受UTF-8编码")
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise ValueError("XML语法无效") from exc
        expected = 'robot' if format == 'urdf' else 'mujoco'
        if name == entrypoint and root.tag != expected:
            raise ValueError(f"入口根节点必须为{expected}")
        if name != entrypoint and not len(root):
            raise ValueError("MJCF include文档必须含至少一个子元素")
        # Inspect included children: MuJoCo removes each included file's wrapper.
        nodes, node_depths, pending = [], {}, [(iter((root,)), 0)]
        while pending:
            iterator, node_depth = pending[-1]
            node = next(iterator, None)
            if node is None:
                pending.pop()
                continue
            total_elements += 1
            if node_depth + insertion_depth > MAX_DEPTH or total_elements > MAX_ELEMENTS:
                raise ValueError("XML元素数量或嵌套深度超过检查上限")
            nodes.append(node)
            node_depths[node] = node_depth + insertion_depth
            if len(node):
                pending.append((iter(node), node_depth + 1))
        effective_nodes = nodes if name == entrypoint else nodes[1:]
        urdf_compilers = root.findall('./mujoco/compiler') if format == 'urdf' else []
        if format == 'urdf' and (len(root.findall('mujoco')) > 1 or len(urdf_compilers) > 1):
            raise ValueError("URDF仅支持一个mujoco/compiler声明")
        for node in effective_nodes:
            if '{' in node.tag or ':' in node.tag:
                raise ValueError("当前不支持XML命名空间或xacro/include扩展")
            if node.tag in {'plugin', 'extension'}:
                raise ValueError("当前不支持原生插件或扩展声明")
            if format == 'mjcf' and node.tag in {'attach', 'model'}:
                raise ValueError("当前不解析MJCF外部模型组合或attach")
            if node.tag == 'compiler':
                if ((format == 'mjcf' and node_depths[node] != 1)
                        or (format == 'urdf' and node not in urdf_compilers)):
                    raise ValueError("compiler必须位于MJCF顶层或URDF的mujoco元素内")
                # MuJoCo parses compiler sections before assets, in expanded-DOM
                # order. Within each section meshdir/texturedir override assetdir.
                # https://mujoco.readthedocs.io/en/stable/XMLreference.html#compiler
                for key in ('assetdir', 'meshdir', 'texturedir'):
                    if key not in node.attrib:
                        continue
                    value = _asset_directory(node.get(key))
                    read_directories[key] = value
                    if key == 'assetdir':
                        compiler['meshdir'] = compiler['texturedir'] = value
                    else:
                        compiler[key] = value
                if 'strippath' in node.attrib:
                    if node.get('strippath') not in {'true', 'false'}:
                        raise ValueError("compiler.strippath必须为true或false")
                    compiler['strippath'] = node.get('strippath') == 'true'
            if node.tag == 'include':
                if format != 'mjcf' or not node.get('file') or len(node):
                    raise ValueError("仅支持带file且无子元素的MJCF include")
            attrs = ('filename',) if format == 'urdf' else (
                'file', 'fileleft', 'fileright', 'filefront', 'fileback', 'fileup', 'filedown')
            for attr in attrs:
                if attr not in node.attrib:
                    continue
                # Always validate the authored value, even if strippath would
                # discard it. Absolute paths, parent traversal and URIs stay out.
                value = str(_package_path(node.get(attr)))
                if len(dependencies) >= MAX_DEPENDENCIES:
                    raise ValueError("依赖数量超过检查上限")
                edge = {'from': name, 'to': None, 'element': node.tag[:MAX_DECLARATION_TEXT]}
                dependencies.append(edge)
                if node.tag == 'include':
                    # Require documented main-file-relative resolution. Native
                    # 3.16 also has an include-directory fallback; deliberately
                    # reject packages requiring that version-specific behavior.
                    target = local_dependency(entrypoint, value)
                    _file_size(target, files)
                    edge['to'] = target
                    visit(target, depth + 1, node_depths[node] - 1)
                else:
                    if format == 'mjcf' and node.tag not in {'mesh', 'hfield', 'skin', 'texture'}:
                        raise ValueError("当前不解析此MJCF元素的外部文件：" + node.tag[:120])
                    assets.append((edge, value, node.tag))
        if format == 'urdf':
            properties.append(_urdf_properties(root, name, summary))
        else:
            joints = [node for node in effective_nodes if node.tag in {'joint', 'freejoint'}]
            geoms = [node for node in effective_nodes if node.tag == 'geom']
            properties.append({'document': name, 'model': summary.text(root.get('model')) if name == entrypoint else None,
                               'body_count': sum(node.tag == 'body' for node in effective_nodes),
                               'geom_count': len(geoms), 'joint_count': len(joints),
                               'joints': summary.sample(joints, summary.attrs),
                               'geom_declarations': summary.sample(geoms, summary.attrs)})
        visiting.remove(name)
        visited.add(name)

    visit(entrypoint)
    # Delay assets until all includes/compiler sections have been visited. A
    # compiler after an asset (including in a later include) still affects it.
    for edge, value, tag in assets:
        directory = compiler['texturedir'] if tag == 'texture' else (
            compiler['meshdir'] if tag in {'mesh', 'hfield', 'skin'} else '')
        if compiler['strippath'] and tag in {'mesh', 'hfield', 'skin', 'texture'}:
            value = PurePosixPath(value).name
        elif format == 'mjcf' and edge['from'] != entrypoint:
            # 3.16 ReadAttrFile probes reader dirs before compiler dirs. If the
            # probe misses, included filenames become include-relative absolute
            # paths, bypassing compiler dirs. Require the main-relative probe
            # to exist rather than incorrectly claiming a different dependency.
            # See 3.16.0 src/xml/xml_util.cc ResolveFilePath and xml.cc IncludeXML.
            key = 'meshdir' if tag == 'mesh' else 'texturedir' if tag == 'texture' else 'assetdir'
            read_directory = read_directories[key] or read_directories['assetdir']
            probe = local_dependency(entrypoint, str(PurePosixPath(read_directory) / value))
            if probe not in files:
                raise ValueError("不支持include目录回退；缺少入口相对依赖：" + probe[:MAX_PATH])
        target = local_dependency(entrypoint, str(PurePosixPath(directory) / value))
        _file_size(target, files)
        edge['to'] = target
    return {'profile': 'utf8-xml-local-dependencies.v2', 'dependencies': dependencies,
            'document_properties': properties, 'declarations_truncated': summary.truncated,
            'limitations': ['XML结构、声明与包内依赖检查；不是完整格式合规、引擎加载、物理或控制验证',
                            '支持包内compiler资产目录和strippath；include及未剥离资产必须可按入口目录解析',
                            '不支持DOCTYPE、插件、命名空间、package URI、绝对/父目录引用、include目录回退或外部模型组合',
                            '声明最多256项、文本最多64 Ki字符；截断时以declarations_truncated标记；资产内容未解析']}


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("GLB JSON含重复键")
        result[key] = value
    return result


def _json_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("GLB JSON含非有限值")
    return number


def _reject_constant(value):
    raise ValueError("GLB JSON含非有限值：" + value)


def _json_document(raw):
    try:
        document = json.loads(raw.decode('utf-8'), parse_constant=_reject_constant,
                              parse_float=_json_number, object_pairs_hook=_json_object)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("GLB JSON语法、编码或嵌套深度无效") from exc
    exhausted = object()
    pending, count = [(iter((document,)), 0)], 0
    while pending:
        iterator, depth = pending[-1]
        value = next(iterator, exhausted)
        if value is exhausted:
            pending.pop()
            continue
        count += 1
        if count > MAX_ELEMENTS or depth > MAX_DEPTH:
            raise ValueError("GLB JSON元素数量或嵌套深度超过检查上限")
        if isinstance(value, dict):
            pending.append((iter(value.values()), depth + 1))
        elif isinstance(value, list):
            pending.append((iter(value), depth + 1))
    return document


def _object_array(document, key):
    value = document.get(key, [])
    if (not isinstance(value, list) or any(not isinstance(item, dict) for item in value)
            or (key in document and not value)):
        raise ValueError(f"GLB {key}必须是非空对象数组")
    return value


def inspect_glb(entrypoint, files, reader):
    with reader(entrypoint) as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError('GLB头部不完整')
        magic, version, length = struct.unpack('<4sII', header)
        if magic != b'glTF' or version != 2 or length != _file_size(entrypoint, files) or length % 4:
            raise ValueError('GLB magic、版本或总长度不匹配')
        stream.seek(0, 2)
        if stream.tell() != length:
            raise ValueError('GLB实际长度与头部不匹配')
        stream.seek(12)
        chunks, document = [], None
        while stream.tell() < length:
            raw = stream.read(8)
            if len(raw) != 8:
                raise ValueError('GLB chunk头部不完整')
            size, kind = struct.unpack('<II', raw)
            if size % 4 or stream.tell() + size > length:
                raise ValueError('GLB chunk长度或对齐无效')
            if not chunks:
                if kind != 0x4E4F534A or size > MAX_DOCUMENT:
                    raise ValueError('GLB首chunk必须是最多8 MiB的JSON')
                document = _json_document(stream.read(size))
            else:
                if len(chunks) != 1 or kind != 0x004E4942:
                    raise ValueError('当前只接受JSON和可选BIN chunk')
                stream.seek(size, 1)
            chunks.append((kind, size))
    if (not isinstance(document, dict) or not isinstance(document.get('asset'), dict)
            or document['asset'].get('version') != '2.0'):
        raise ValueError('GLB asset.version必须为2.0')
    if 'minVersion' in document['asset'] and document['asset']['minVersion'] != '2.0':
        raise ValueError('当前不支持该GLB asset.minVersion')
    arrays = {key: _object_array(document, key) for key in (
        'buffers', 'bufferViews', 'images', 'meshes', 'nodes', 'animations', 'accessors',
        'materials', 'textures', 'samplers', 'scenes', 'skins', 'cameras')}
    for key in ('extensionsRequired', 'extensionsUsed'):
        value = document.get(key, [])
        if (not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value)
                or len(set(value)) != len(value) or (key in document and not value)):
            raise ValueError(f'GLB {key}必须是非空且唯一的字符串数组')
    if not set(document.get('extensionsRequired', [])).issubset(document.get('extensionsUsed', [])):
        raise ValueError('GLB extensionsRequired必须列入extensionsUsed')
    dependencies = []

    def dependency(uri, kind, minimum=0):
        target = local_dependency(entrypoint, uri)
        if _file_size(target, files) < minimum:
            raise ValueError('GLB外部buffer长度不足：' + target)
        if len(dependencies) >= MAX_DEPENDENCIES:
            raise ValueError("依赖数量超过检查上限")
        dependencies.append({'from': entrypoint, 'to': target, 'element': kind})

    buffers, views = arrays['buffers'], arrays['bufferViews']
    internal_buffer = False
    for index, buffer in enumerate(buffers):
        size = buffer.get('byteLength')
        if type(size) is not int or size <= 0:
            raise ValueError('GLB buffer.byteLength无效')
        if 'uri' in buffer:
            dependency(buffer['uri'], 'buffer', size)
        elif index != 0 or len(chunks) != 2 or not size <= chunks[1][1] <= size + 3:
            raise ValueError('GLB内嵌buffer与BIN chunk不匹配')
        else:
            internal_buffer = True
    if len(chunks) == 2 and not internal_buffer:
        raise ValueError('GLB BIN chunk缺少对应的内嵌buffer声明')
    for view in views:
        index, offset, size = view.get('buffer'), view.get('byteOffset', 0), view.get('byteLength')
        if (any(type(value) is not int for value in (index, offset, size))
                or not 0 <= index < len(buffers) or offset < 0 or size <= 0
                or offset + size > buffers[index]['byteLength']):
            raise ValueError('GLB bufferView越界或长度无效')
    for item in arrays['images']:
        if ('uri' in item) == ('bufferView' in item):
            raise ValueError('GLB image必须且只能指定uri或bufferView')
        if 'mimeType' in item and (not isinstance(item['mimeType'], str) or not item['mimeType']):
            raise ValueError('GLB image.mimeType无效')
        if 'uri' in item:
            dependency(item['uri'], 'image')
        elif (type(item['bufferView']) is not int or not 0 <= item['bufferView'] < len(views)
              or not item.get('mimeType')):
            raise ValueError('GLB image.bufferView或mimeType无效')
    summary = _Declarations()
    required = document.get('extensionsRequired', [])
    properties = {'mesh_count': len(arrays['meshes']), 'node_count': len(arrays['nodes']),
                  'animation_count': len(arrays['animations']), 'extensions_required_count': len(required),
                  'extensions_required': summary.sample(required, summary.text)}
    return {'profile': 'glb2-container-local-dependencies.v1', 'dependencies': dependencies,
            'document_properties': properties, 'declarations_truncated': summary.truncated,
            'limitations': ['仅检查GLB2容器、JSON对象结构、buffer区间及本地文件依赖；不是完整glTF合规验证',
                            '不验证材质/几何/扩展内容、图像内容、渲染、引擎加载或物理',
                            '当前不支持data URI、URL和父目录引用；扩展声明可能截断']}


def inspect_document(format, entrypoint, files, reader):
    _package_path(entrypoint)
    _file_size(entrypoint, files)
    if format in {'urdf', 'mjcf'}:
        return inspect_xml(entrypoint, files, reader, format)
    if format == 'glb':
        return inspect_glb(entrypoint, files, reader)
    raise NotImplementedError('当前格式检查支持URDF、MJCF、GLB；其他文件仍可保存和导出')
