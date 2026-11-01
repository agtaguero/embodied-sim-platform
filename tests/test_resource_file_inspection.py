"""Bounded inspection tests plus optional native MuJoCo path-semantics checks."""
import io
import json
import struct
import zlib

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
    ('<mujoco><compiler meshdir="../meshes"/></mujoco>', {}),
    ('<mujoco><asset><model file="child.xml"/></asset></mujoco>', {}),
    ('<mujoco><worldbody><attach model="child"/></worldbody></mujoco>', {}),
])
def test_mjcf_rejects_bad_includes_or_unsupported_path_semantics(main, extra):
    with pytest.raises(ValueError):
        inspect('mjcf', 'main.xml', main, extra)


def test_mjcf_texture_cube_dependencies_are_checked():
    with pytest.raises(ValueError, match='missing.png'):
        inspect('mjcf', 'main.xml', '<mujoco><asset><texture fileleft="missing.png"/></asset></mujoco>')


@pytest.mark.parametrize('directory', ['assets', 'assets/', '网格/robot parts/'])
def test_compiler_meshdir_accepts_safe_package_directories(directory):
    result = inspect('mjcf', 'models/main.xml',
        f'<mujoco><compiler meshdir="{directory}"/><asset><mesh file="body.obj"/></asset></mujoco>',
        {f'models/{directory.rstrip("/")}/body.obj': b'mesh'})
    assert result['dependencies'][0]['to'] == f'models/{directory.rstrip("/")}/body.obj'


@pytest.mark.parametrize('directory', ['', '.', './'])
def test_empty_compiler_directory_means_entrypoint_directory(directory):
    result = inspect('mjcf', 'models/main.xml',
        f'<mujoco><compiler assetdir="{directory}"/><asset><mesh file="body.obj"/></asset></mujoco>',
        {'models/body.obj': b'mesh'})
    assert result['dependencies'][0]['to'] == 'models/body.obj'


@pytest.mark.parametrize('attribute', ['assetdir', 'meshdir', 'texturedir'])
@pytest.mark.parametrize('directory', ['../assets', '/assets', 'https://host/assets', 'C:/assets',
    'assets/../other', 'assets//', ' assets', 'assets%2Fother', 'assets\\other'])
def test_compiler_rejects_unsafe_directories_even_if_overridden(attribute, directory):
    with pytest.raises(ValueError):
        inspect('mjcf', 'main.xml', f'<mujoco><compiler {attribute}="{directory}"/>'
            '<compiler assetdir="safe" meshdir="safe" texturedir="safe"/></mujoco>')


def test_compiler_directories_apply_after_all_includes_in_semantic_order():
    result = inspect('mjcf', 'models/main.xml', '''<mujoco>
        <compiler meshdir="early" texturedir="old_textures"/>
        <include file="parts/options.xml"/><compiler texturedir="textures"/>
        <asset><texture fileleft="left.png"/></asset></mujoco>''', {
        'models/parts/options.xml': '''<wrapper><asset><mesh file="body.obj"/></asset>
            <compiler assetdir="common" meshdir="meshes"/></wrapper>''',
        'models/meshes/body.obj': b'mesh', 'models/textures/left.png': b'image',
    })
    assert [edge['to'] for edge in result['dependencies']] == [
        'models/parts/options.xml', 'models/meshes/body.obj', 'models/textures/left.png']


def test_mjcf_included_assets_requiring_native_directory_fallback_are_explicitly_rejected():
    # 3.16 can fall back to parts/body.obj. This profile requires main-relative
    # assets so that compiling the original bytes cannot read a different file.
    with pytest.raises(ValueError, match='include目录回退'):
        inspect('mjcf', 'main.xml', '<mujoco><compiler meshdir="meshes"/>'
            '<include file="parts/assets.xml"/></mujoco>', {
            'parts/assets.xml': '<wrapper><asset><mesh file="body.obj"/></asset></wrapper>',
            'parts/body.obj': b'mesh',
        })


@pytest.mark.parametrize('format, content', [
    ('mjcf', '<mujoco><compiler strippath="true" meshdir="assets"/>'
        '<asset><mesh file="nested/body.obj"/></asset></mujoco>'),
    ('urdf', '<robot><mujoco><compiler strippath="true" meshdir="assets"/></mujoco>'
        '<link name="base"><collision><geometry><mesh filename="nested/body.obj"/>'
        '</geometry></collision></link></robot>'),
])
def test_strippath_uses_basename_inside_compiler_directory(format, content):
    result = inspect(format, 'models/main.xml', content, {'models/assets/body.obj': b'mesh'})
    assert result['dependencies'][0]['to'] == 'models/assets/body.obj'


@pytest.mark.parametrize('value', ['../body.obj', '/body.obj', 'package://arm/body.obj'])
def test_strippath_never_excuses_unsafe_authored_paths(value):
    with pytest.raises(ValueError):
        inspect('mjcf', 'main.xml', f'<mujoco><compiler strippath="true"/>'
            f'<asset><mesh file="{value}"/></asset></mujoco>', {'body.obj': b'mesh'})


@pytest.mark.parametrize('content', [
    '<mujoco><compiler strippath="yes"/></mujoco>',
    '<mujoco><worldbody><compiler meshdir="assets"/></worldbody></mujoco>',
    '<mujoco><worldbody><flexcomp file="points.msh"/></worldbody></mujoco>',
])
def test_unhandled_compiler_or_asset_semantics_fail_explicitly(content):
    with pytest.raises(ValueError):
        inspect('mjcf', 'main.xml', content, {'points.msh': b'data'})


_TETRAHEDRON_OBJ = b'v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n'
_MESH_ASSET = '<asset><mesh name="shape" file="body.obj"/></asset>'
_MESH_WORLD = '<worldbody><geom type="mesh" mesh="shape"/></worldbody>'


@pytest.mark.parametrize('compiler, sections, extra, target', [
    ('<compiler meshdir="assets/"/>', _MESH_ASSET, {}, 'assets/body.obj'),
    ('<compiler meshdir="meshes" assetdir="common" texturedir="images"/>',
        _MESH_ASSET, {}, 'meshes/body.obj'),
    ('<compiler meshdir="old"/>', '<include file="parts/assets.xml"/><compiler assetdir="new"/>',
        {'parts/assets.xml': '<wrapper>' + _MESH_ASSET + '</wrapper>',
         'old/body.obj': b'only an existence probe; never valid mesh content'}, 'new/body.obj'),
    ('', _MESH_ASSET + '<include file="parts/compiler.xml"/>',
        {'parts/compiler.xml': '<wrapper><compiler meshdir="assets"/></wrapper>'}, 'assets/body.obj'),
    ('<compiler meshdir="old" strippath="true"/>', '<include file="parts/assets.xml"/>',
        {'parts/assets.xml': '<wrapper>' + _MESH_ASSET.replace('body.obj', 'nested/body.obj')
         + '<compiler meshdir="assets"/></wrapper>'}, 'assets/body.obj'),
])
def test_static_mjcf_dependency_matches_native_loader(tmp_path, compiler, sections, extra, target):
    mujoco = pytest.importorskip('mujoco')
    content = '<mujoco>' + compiler + sections + _MESH_WORLD + '</mujoco>'
    package = {f'models/{key}': value for key, value in {**extra, target: _TETRAHEDRON_OBJ}.items()}
    result = inspect('mjcf', 'models/main.xml', content, package)
    assert [edge['to'] for edge in result['dependencies'] if edge['element'] == 'mesh'] == ['models/' + target]
    for name, value in {'models/main.xml': content, **package}.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)
    model = mujoco.MjModel.from_xml_path(str(tmp_path / 'models/main.xml'))
    assert model.nmesh == model.ngeom == 1
    assert model.mesh_vertnum[0] == 4
    # Removing the statically selected asset must prevent original-byte loading.
    (tmp_path / 'models' / target).unlink()
    with pytest.raises(ValueError):
        mujoco.MjModel.from_xml_path(str(tmp_path / 'models/main.xml'))


@pytest.mark.parametrize('strippath, filename', [('false', 'nested/body.obj'), ('true', 'ignored/body.obj')])
def test_static_urdf_dependency_matches_native_loader(tmp_path, strippath, filename):
    mujoco = pytest.importorskip('mujoco')
    content = f'<robot name="arm"><mujoco><compiler meshdir="assets" strippath="{strippath}"/></mujoco>' \
        f'<link name="base"><collision><geometry><mesh filename="{filename}"/></geometry></collision></link></robot>'
    target = 'assets/body.obj' if strippath == 'true' else 'assets/nested/body.obj'
    result = inspect('urdf', 'robot.urdf', content, {target: _TETRAHEDRON_OBJ})
    assert result['dependencies'][0]['to'] == target
    path = tmp_path / target
    path.parent.mkdir(parents=True)
    path.write_bytes(_TETRAHEDRON_OBJ)
    (tmp_path / 'robot.urdf').write_text(content)
    model = mujoco.MjModel.from_xml_path(str(tmp_path / 'robot.urdf'))
    assert model.nmesh == model.ngeom == 1


def _test_png():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', 1, 1, 8, 2, 0, 0, 0)) \
        + chunk(b'IDAT', zlib.compress(b'\0\xff\0\0')) + chunk(b'IEND', b'')


@pytest.mark.parametrize('kind, declaration, target, data, extra', [
    ('texture', '<texture name="image" type="2d" file="picture.png"/>',
        'images/picture.png', _test_png(), {}),
    ('texture', '<texture name="image" type="cube" fileleft="picture.png"/>',
        'images/picture.png', _test_png(), {}),
    ('hfield', '<hfield name="ground" size="1 1 1 1" file="ground.hfield"/>',
        'meshes/ground.hfield', struct.pack('<2i4f', 2, 2, 0, 1, 1, 0),
        {'common/ground.hfield': b'existence probe, not height data'}),
])
def test_included_texture_and_heightfield_paths_match_native_loader(tmp_path, kind, declaration, target, data, extra):
    mujoco = pytest.importorskip('mujoco')
    content = '<mujoco><compiler assetdir="common" meshdir="meshes" texturedir="images"/>' \
        '<include file="parts/assets.xml"/></mujoco>'
    package = {'parts/assets.xml': '<wrapper><asset>' + declaration + '</asset></wrapper>',
               target: data, **extra}
    result = inspect('mjcf', 'main.xml', content, package)
    assert [edge['to'] for edge in result['dependencies'] if edge['element'] == kind] == [target]
    for name, value in {'main.xml': content, **package}.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)
    model = mujoco.MjModel.from_xml_path(str(tmp_path / 'main.xml'))
    assert (model.ntex if kind == 'texture' else model.nhfield) == 1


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


def test_xml_depth_budget_applies_to_expanded_include_tree(monkeypatch):
    monkeypatch.setattr(inspection, 'MAX_DEPTH', 3)
    with pytest.raises(ValueError, match='深度'):
        inspect('mjcf', 'main.xml', '<mujoco><worldbody><include file="part.xml"/></worldbody></mujoco>', {
            'part.xml': '<wrapper><body><body><geom/></body></body></wrapper>',
        })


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
