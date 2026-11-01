"""In-memory hostile-input and dependency tests; no native engine is loaded."""
import io
import json
import struct

import pytest

from local_platform.resource_files import inspect as inspection


JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def inspect(format, entrypoint, content, extra=None, sizes=None):
    payloads = {entrypoint: content, **(extra or {})}
    payloads = {key: value.encode() if isinstance(value, str) else value for key, value in payloads.items()}
    files = {name: {'size_bytes': len(value)} for name, value in payloads.items()}
    for name, size in (sizes or {}).items():
        files[name]['size_bytes'] = size
    return inspection.inspect_document(format, entrypoint, files, lambda name: io.BytesIO(payloads[name]))


def glb(document=None, binary=None, *, raw_json=None, chunks=None):
    if chunks is None:
        raw = raw_json if raw_json is not None else json.dumps(document or {'asset': {'version': '2.0'}}).encode()
        chunks = [(JSON_CHUNK, raw + b' ' * (-len(raw) % 4))]
        if binary is not None:
            chunks.append((BIN_CHUNK, binary + b'\0' * (-len(binary) % 4)))
    payload = b''.join(struct.pack('<II', len(data), kind) + data for kind, data in chunks)
    return struct.pack('<4sII', b'glTF', 2, len(payload) + 12) + payload


def inspect_glb(document=None, **kwargs):
    return inspect('glb', 'model.glb', glb(document, **kwargs))


def test_urdf_declarations_and_local_dependencies():
    result = inspect('urdf', 'models/robot.urdf', '''<robot name="arm">
      <link name="base"><visual><geometry><mesh filename="meshes/base.stl"/></geometry></visual>
      <inertial><mass value="2"/></inertial></link>
      <link name="tip"><collision><geometry><sphere radius="1"/></geometry></collision></link>
      <joint name="hinge" type="revolute"><parent link="base"/><child link="tip"/>
      <limit lower="-1" upper="1" effort="10" velocity="2"/></joint></robot>''',
      {'models/meshes/base.stl': b'opaque bytes'})
    assert result['dependencies'] == [{'from': 'models/robot.urdf', 'to': 'models/meshes/base.stl', 'element': 'mesh'}]
    props, = result['document_properties']
    assert props['links'] == ['base', 'tip']
    assert props['joints'][0]['limit']['lower'] == '-1'
    assert props['visual_count'] == props['collision_count'] == 1
    assert props['inertial_declarations'] == [{'value': '2'}]
    assert result['declarations_truncated'] is False
    assert '引擎加载' in result['limitations'][0]


@pytest.mark.parametrize('path', ['', '.', '..', '../secret', '/secret', '//host/file', 'a/../b', 'a/./b',
    './file', 'a//b', 'a/', '.hidden/file', 'file\\part', 'C:/file', 'https://host/file', 'file://file',
    'package://pkg/file', '%2e%2e/file', 'a?b', 'a#b', 'a\0b', 'a\nb', 'a\x7fb', ' file', 'file ', 'x' * 513, None, 42])
def test_dependency_rejects_escape_or_noncanonical_paths(path):
    with pytest.raises(ValueError):
        inspection.local_dependency('models/main.xml', path)


def test_dependency_accepts_unicode_and_internal_spaces():
    assert inspection.local_dependency('models/main.xml', '网格/robot body.obj') == 'models/网格/robot body.obj'


@pytest.mark.parametrize('xml', [
    '<!DOCTYPE robot [<!ENTITY x "entity">]><robot name="&x;"><link name="base"/></robot>',
    '<!DOCTYPE robot SYSTEM "file:///etc/passwd"><robot><link name="base"/></robot>',
    '<robot><link name="base">',
    '<robot xmlns="urn:x"><link name="base"/></robot>',
    '<robot><link name="base"/><x:include xmlns:x="http://www.w3.org/2001/XInclude" href="a.xml"/></robot>',
    '<?xml version="1.0" encoding = "ISO-8859-1"?><robot><link name="base"/></robot>',
    '<robot><link name="base"/><include filename="a.xml"/></robot>',
    '<robot><link name="base"/><plugin filename="test.so"/></robot>',
    '<mujoco/>',
])
def test_xml_rejects_hostile_or_unsupported_constructs(xml):
    with pytest.raises(ValueError):
        inspect('urdf', 'robot.urdf', xml, {'a.xml': '<link name="extra"/>', 'test.so': b'ELF'})


def test_xml_utf16_and_bad_utf8_rejected():
    for payload in ['<robot><link name="base"/></robot>'.encode('utf-16'), b'\xff']:
        with pytest.raises(ValueError):
            inspect('urdf', 'robot.urdf', payload)


def test_xml_utf8_bom_supported():
    assert inspect('urdf', 'robot.urdf', b'\xef\xbb\xbf<robot><link name="base"/></robot>')['document_properties'][0]['link_count'] == 1


@pytest.mark.parametrize('body', [
    '', '<link/>', '<link name=" "/>', '<link name="a"/><link name="a"/>',
    '<link name="a"/><link name="b"/>',
    '<link name="a"/><joint name="j" type="unknown"><parent link="a"/><child link="a"/></joint>',
    '<link name="a"/><joint name="j" type="fixed"><parent link="a"/><child link="absent"/></joint>',
    '<link name="a"/><joint name="j" type="fixed"><parent link="a"/><child link="a"/></joint>',
    '<link name="a"/><link name="b"/><joint name="j" type="fixed"><parent link="a"/><parent link="a"/><child link="b"/></joint>',
    '<link name="a"/><link name="b"/><joint name="j" type="fixed"><parent link="a"/><child link="b"/></joint><joint name="k" type="fixed"><parent link="b"/><child link="a"/></joint>',
    '<link name="a"/><link name="b"/><joint name="j" type="fixed"><parent link="a"/><child link="b"/></joint><joint name="k" type="fixed"><parent link="a"/><child link="b"/></joint>',
])
def test_urdf_rejects_invalid_link_joint_structure(body):
    with pytest.raises(ValueError):
        inspect('urdf', 'robot.urdf', '<robot>' + body + '</robot>')


def test_mjcf_nested_includes_and_assets_are_main_file_relative():
    result = inspect('mjcf', 'models/main.xml', '<mujoco model="arm"><include file="parts/one.xml"/></mujoco>', {
        'models/parts/one.xml': '<wrapper><include file="parts/two.xml"/></wrapper>',
        'models/parts/two.xml': '<wrapper><asset><mesh name="mesh" file="meshes/body.obj"/></asset><worldbody><body><joint name="hinge"/><geom type="mesh" mesh="mesh"/></body></worldbody></wrapper>',
        'models/meshes/body.obj': b'opaque mesh',
    })
    assert [edge['to'] for edge in result['dependencies']] == ['models/parts/one.xml', 'models/parts/two.xml', 'models/meshes/body.obj']
    props = {item['document']: item for item in result['document_properties']}
    assert props['models/parts/two.xml']['body_count'] == 1
    assert props['models/parts/two.xml']['joints'] == [{'name': 'hinge'}]
    assert props['models/main.xml']['model'] == 'arm'


def test_mjcf_does_not_resolve_nested_include_from_including_directory():
    with pytest.raises(ValueError, match='缺少依赖'):
        inspect('mjcf', 'main.xml', '<mujoco><include file="parts/one.xml"/></mujoco>', {
            'parts/one.xml': '<wrapper><include file="two.xml"/></wrapper>',
            'parts/two.xml': '<wrapper><worldbody/></wrapper>',
        })


@pytest.mark.parametrize('main, extra', [
    ('<mujoco><include file="main.xml"/></mujoco>', {}),
    ('<mujoco><include file="a.xml"/></mujoco>', {'a.xml': '<wrapper><include file="main.xml"/></wrapper>'}),
    ('<mujoco><include file="a.xml"/><include file="a.xml"/></mujoco>', {'a.xml': '<wrapper><worldbody/></wrapper>'}),
    ('<mujoco><include file="a.xml"/></mujoco>', {'a.xml': '<wrapper/>'}),
    ('<mujoco><include/></mujoco>', {}),
    ('<mujoco><include file="a.xml"><body/></include></mujoco>', {'a.xml': '<wrapper><worldbody/></wrapper>'}),
    ('<mujoco><compiler meshdir="meshes"/></mujoco>', {}),
    ('<mujoco><asset><model file="child.xml"/></asset></mujoco>', {}),
    ('<mujoco><worldbody><attach model="child"/></worldbody></mujoco>', {}),
])
def test_mjcf_rejects_bad_includes_or_unsupported_path_semantics(main, extra):
    with pytest.raises(ValueError):
        inspect('mjcf', 'main.xml', main, extra)


def test_mjcf_texture_cube_dependencies_are_checked():
    with pytest.raises(ValueError, match='missing.png'):
        inspect('mjcf', 'main.xml', '<mujoco><asset><texture fileleft="missing.png"/></asset></mujoco>')


@pytest.mark.parametrize('constant, value, xml, extra', [
    ('MAX_DOCUMENT', 10, '<mujoco/>   ', {}),
    ('MAX_XML_BYTES', 80, '<mujoco><include file="a.xml"/></mujoco>', {'a.xml': '<wrapper><worldbody/><worldbody/><worldbody/></wrapper>'}),
    ('MAX_XML_DOCUMENTS', 1, '<mujoco><include file="a.xml"/></mujoco>', {'a.xml': '<wrapper><worldbody/></wrapper>'}),
    ('MAX_ELEMENTS', 1, '<mujoco><worldbody/></mujoco>', {}),
    ('MAX_DEPTH', 1, '<mujoco><worldbody><body/></worldbody></mujoco>', {}),
    ('MAX_DEPENDENCIES', 1, '<mujoco><asset><mesh file="a"/><mesh file="b"/></asset></mujoco>', {'a': b'', 'b': b''}),
])
def test_xml_resource_limits(monkeypatch, constant, value, xml, extra):
    monkeypatch.setattr(inspection, constant, value)
    with pytest.raises(ValueError, match='上限'):
        inspect('mjcf', 'main.xml', xml, extra)


def test_xml_include_depth_limit():
    extra = {f'{index}.xml': f'<wrapper><include file="{index + 1}.xml"/></wrapper>' for index in range(34)}
    extra['34.xml'] = '<wrapper><worldbody/></wrapper>'
    with pytest.raises(ValueError, match='深度'):
        inspect('mjcf', 'main.xml', '<mujoco><include file="0.xml"/></mujoco>', extra)


def test_xml_rejects_actual_bytes_larger_than_recorded(monkeypatch):
    monkeypatch.setattr(inspection, 'MAX_DOCUMENT', 10)
    with pytest.raises(ValueError):
        inspect('mjcf', 'main.xml', '<mujoco/>      ', sizes={'main.xml': 1})


def test_declarations_share_output_budget_across_include_files(monkeypatch):
    monkeypatch.setattr(inspection, 'MAX_DECLARATIONS', 3)
    monkeypatch.setattr(inspection, 'MAX_RETURN_TEXT', 30)
    monkeypatch.setattr(inspection, 'MAX_DECLARATION_TEXT', 10)
    part = '<wrapper>' + '<geom name="' + 'x' * 100 + '"/>' + '<geom/><geom/></wrapper>'
    result = inspect('mjcf', 'main.xml', '<mujoco><include file="a.xml"/><include file="b.xml"/></mujoco>', {'a.xml': part, 'b.xml': part})
    assert result['declarations_truncated'] is True
    assert sum(len(item['geom_declarations']) for item in result['document_properties']) == 3
    assert sum(item['geom_count'] for item in result['document_properties']) == 6
    assert len(result['document_properties'][0]['geom_declarations'][0]['name']) == 10


def test_minimal_glb_and_embedded_buffer_pass():
    assert inspect_glb()['document_properties']['mesh_count'] == 0
    result = inspect_glb({'asset': {'version': '2.0'}, 'buffers': [{'byteLength': 5}],
        'bufferViews': [{'buffer': 0, 'byteOffset': 1, 'byteLength': 4}],
        'images': [{'bufferView': 0, 'mimeType': 'image/png'}]}, binary=b'12345')
    assert result['dependencies'] == []
    assert result['declarations_truncated'] is False


def test_glb_external_files_relative_to_entrypoint():
    result = inspect('glb', 'models/item.glb', glb({'asset': {'version': '2.0'},
        'buffers': [{'byteLength': 4, 'uri': 'data/buffer.bin'}], 'images': [{'uri': 'images/color.png'}]}),
        {'models/data/buffer.bin': b'123456', 'models/images/color.png': b'opaque image'})
    assert [edge['to'] for edge in result['dependencies']] == ['models/data/buffer.bin', 'models/images/color.png']


@pytest.mark.parametrize('payload', [
    b'', b'glTF', struct.pack('<4sII', b'glTF', 2, 12),
    glb(chunks=[(BIN_CHUNK, b'1234')]),
    glb(chunks=[(JSON_CHUNK, b'{}')]),
    glb(chunks=[(JSON_CHUNK, b'{}  '), (JSON_CHUNK, b'{}  ')]),
    glb(chunks=[(JSON_CHUNK, b'{}  '), (BIN_CHUNK, b''), (BIN_CHUNK, b'')]),
    struct.pack('<4sII', b'glTF', 2, 16) + b'1234',
    struct.pack('<4sII', b'glTF', 2, 20) + struct.pack('<II', 8, JSON_CHUNK),
])
def test_glb_rejects_invalid_container_without_crashing(payload):
    with pytest.raises(ValueError):
        inspect('glb', 'model.glb', payload)


def test_glb_validates_physical_length_even_when_metadata_matches_header():
    payload = glb({'asset': {'version': '2.0'}, 'buffers': [{'byteLength': 4}]}, b'1234')
    with pytest.raises(ValueError, match='实际长度'):
        inspect('glb', 'model.glb', payload[:-4], sizes={'model.glb': len(payload)})


@pytest.mark.parametrize('raw', [b'[]', b'null', b'42', b'"string"', b'{', b'\xff',
    b'{"asset":{"version":"2.0"},"extras":NaN}',
    b'{"asset":{"version":"2.0"},"extras":1e999}',
    b'{"asset":{"version":"2.0","version":"2.0"}}',
    b'[' * 1200 + b']' * 1200])
def test_glb_rejects_bad_or_ambiguous_json(raw):
    with pytest.raises(ValueError):
        inspect_glb(raw_json=raw)


@pytest.mark.parametrize('patch', [
    {'asset': None}, {'asset': []}, {'asset': '2.0'}, {'asset': {'version': 2}},
    {'asset': {'version': '2.0', 'minVersion': '2.1'}},
    {'buffers': None}, {'buffers': {}}, {'buffers': 'bad'}, {'buffers': [None]}, {'buffers': []},
    {'bufferViews': [1]}, {'images': [None]}, {'meshes': {}}, {'nodes': 'bad'}, {'animations': False},
    {'extensionsRequired': None}, {'extensionsRequired': [[]]},
    {'extensionsRequired': ['X'], 'extensionsUsed': ['Y']},
    {'extensionsUsed': ['X', 'X']}, {'extensionsUsed': ['']},
])
def test_glb_rejects_invalid_json_shapes(patch):
    with pytest.raises(ValueError):
        inspect_glb({'asset': {'version': '2.0'}, **patch})


@pytest.mark.parametrize('buffers', [
    [{'byteLength': True}], [{'byteLength': 0}], [{'byteLength': -1}], [{'byteLength': '4'}], [{}],
    [{'byteLength': 4, 'uri': ''}], [{'byteLength': 4, 'uri': None}],
    [{'byteLength': 4, 'uri': 'data:application/octet-stream;base64,AAAA'}],
    [{'byteLength': 4, 'uri': '../escape'}], [{'byteLength': 4}],
])
def test_glb_rejects_invalid_buffer_declarations(buffers):
    with pytest.raises(ValueError):
        inspect_glb({'asset': {'version': '2.0'}, 'buffers': buffers})


def test_glb_rejects_short_external_buffer():
    with pytest.raises(ValueError, match='长度不足'):
        inspect('glb', 'model.glb', glb({'asset': {'version': '2.0'}, 'buffers': [{'byteLength': 5, 'uri': 'data.bin'}]}), {'data.bin': b'1234'})


@pytest.mark.parametrize('buffers,binary', [
    (None, b'1234'), ([{'byteLength': 5}], b'1234'), ([{'byteLength': 1}], b'12345678'),
    ([{'byteLength': 4}, {'byteLength': 4}], b'1234'),
])
def test_glb_rejects_bin_buffer_mismatch(buffers, binary):
    document = {'asset': {'version': '2.0'}}
    if buffers is not None:
        document['buffers'] = buffers
    with pytest.raises(ValueError):
        inspect_glb(document, binary=binary)


@pytest.mark.parametrize('view', [
    {'buffer': 0, 'byteLength': 5}, {'buffer': True, 'byteLength': 4}, {'buffer': 1, 'byteLength': 4},
    {'buffer': 0, 'byteLength': 0}, {'buffer': 0, 'byteOffset': -1, 'byteLength': 1},
    {'buffer': 0, 'byteOffset': 3, 'byteLength': 2}, {'buffer': 0, 'byteOffset': False, 'byteLength': 4},
])
def test_glb_rejects_invalid_buffer_views(view):
    with pytest.raises(ValueError):
        inspect_glb({'asset': {'version': '2.0'}, 'buffers': [{'byteLength': 4}], 'bufferViews': [view]}, binary=b'1234')


@pytest.mark.parametrize('image', [{}, {'bufferView': 0}, {'bufferView': True, 'mimeType': 'image/png'},
    {'bufferView': 1, 'mimeType': 'image/png'}, {'bufferView': 0, 'mimeType': []},
    {'bufferView': 0, 'mimeType': 'image/png', 'uri': 'image.png'}, {'uri': ''}, {'uri': 'https://example.com/a.png'}])
def test_glb_rejects_invalid_image_sources(image):
    with pytest.raises(ValueError):
        inspect_glb({'asset': {'version': '2.0'}, 'buffers': [{'byteLength': 4}],
            'bufferViews': [{'buffer': 0, 'byteLength': 4}], 'images': [image]}, binary=b'1234')


@pytest.mark.parametrize('constant,value', [('MAX_DOCUMENT', 4), ('MAX_ELEMENTS', 2), ('MAX_DEPTH', 1)])
def test_glb_json_budget_limits(monkeypatch, constant, value):
    monkeypatch.setattr(inspection, constant, value)
    with pytest.raises(ValueError):
        inspect_glb()


def test_glb_extension_names_are_bounded(monkeypatch):
    monkeypatch.setattr(inspection, 'MAX_DECLARATIONS', 1)
    monkeypatch.setattr(inspection, 'MAX_DECLARATION_TEXT', 3)
    result = inspect_glb({'asset': {'version': '2.0'}, 'extensionsUsed': ['EXT_A', 'EXT_B'], 'extensionsRequired': ['EXT_A', 'EXT_B']})
    assert result['document_properties']['extensions_required'] == ['EXT']
    assert result['document_properties']['extensions_required_count'] == 2
    assert result['declarations_truncated'] is True


def test_unsupported_format_is_explicit():
    with pytest.raises(NotImplementedError):
        inspect('fbx', 'item.fbx', b'opaque')
