"""A bounded GLB viewing profile, separate from engine/physics compatibility."""
from io import BytesIO
import json
import struct
from urllib.parse import urlencode

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from ..resource_files.inspect import inspect_document, local_dependency
from ..resources.service import reference

MAX_VISUAL_BYTES = 64 * 1024**2
MAX_ITEMS = 4096
MAX_ACCESSOR_ELEMENTS = 1000000
MAX_DRAW_ELEMENTS = 2000000
MAX_IMAGE_PIXELS = 4 * 1024**2
MAX_TOTAL_IMAGE_PIXELS = 16 * 1024**2
MATERIAL_EXTENSIONS = {'KHR_materials_unlit', 'KHR_materials_clearcoat', 'KHR_materials_transmission',
    'KHR_materials_volume', 'KHR_materials_ior', 'KHR_materials_sheen', 'KHR_materials_specular',
    'KHR_materials_emissive_strength', 'KHR_materials_iridescence', 'KHR_materials_anisotropy',
    'KHR_materials_dispersion', 'KHR_texture_transform', 'KHR_materials_pbrSpecularGlossiness'}


def visual_bundle(files_service, resource_id, version_id):
    record = files_service.record(resource_id, version_id); data = record['data']
    if not ((record['kind'] == 'asset' and data['format'] == 'glb') or
            (record['kind'] == 'adaptation' and str(data['entrypoint']).lower().endswith('.glb'))):
        raise HTTPException(422, '此视觉入口只接受GLB；MJCF和URDF请运行原生加载检查')
    files = {item['path']: item for item in data['files']}
    if not files or sum(item['size_bytes'] for item in files.values()) > MAX_VISUAL_BYTES:
        raise HTTPException(413, '交互GLB预览要求具备实际文件，且总量不超过64 MiB')
    status = files_service.status(resource_id, version_id)
    if not status['complete']: raise HTTPException(409, 'GLB文件缺失或损坏，不能预览')
    try:
        inspection = inspect_document('glb', data['entrypoint'], files, lambda path: files_service.open_verified(files[path]))
        with files_service.open_verified(files[data['entrypoint']]) as stream:
            raw = stream.read(MAX_VISUAL_BYTES + 1)
        json_size, kind = struct.unpack_from('<II', raw, 12)
        document = json.loads(raw[20:20 + json_size])
        binary_offset = 20 + json_size + 8
        binary = raw[binary_offset:] if binary_offset <= len(raw) else b''
        for key in ('accessors','nodes','meshes','textures','images','materials','skins','animations'):
            value = document.get(key, [])
            if not isinstance(value, list) or len(value) > MAX_ITEMS or any(not isinstance(x, dict) for x in value):
                raise ValueError('GLB ' + key + '数量或结构超过预览范围')
        # GLTFLoader builds every animation track during parsing, even when no
        # animation is played. Shared accessors can expand per channel, so the
        # unique-accessor budget cannot bound this static preview's allocations.
        if document.get('animations'):
            raise ValueError('当前静态GLB预览不接受动画；动画轨道会在解析时分配内存')
        required = document.get('extensionsRequired', [])
        if not isinstance(required, list) or any(not isinstance(x, str) for x in required) or set(required) - MATERIAL_EXTENSIONS:
            raise ValueError('GLB要求当前预览未接入的扩展或解码器')
        accessors = document.get('accessors', [])
        if any(type(x.get('count')) is not int or x['count'] < 0 for x in accessors) or sum(x['count'] for x in accessors) > MAX_ACCESSOR_ELEMENTS:
            raise ValueError('GLB accessor总元素数超过100万或无效')
        for accessor in accessors:
            sparse = accessor.get('sparse')
            if sparse is not None and (not isinstance(sparse, dict) or type(sparse.get('count')) is not int or not 0 <= sparse['count'] <= accessor['count']):
                raise ValueError('GLB sparse accessor范围无效')
        meshes = document.get('meshes', [])
        mesh_elements = []
        for mesh in meshes:
            primitives = mesh.get('primitives', [])
            if not isinstance(primitives, list) or len(primitives) > MAX_ITEMS or any(not isinstance(x, dict) for x in primitives):
                raise ValueError('GLB网格primitive列表无效')
            total = 0
            for primitive in primitives:
                extensions = primitive.get('extensions', {})
                if not isinstance(extensions, dict) or 'KHR_draco_mesh_compression' in extensions:
                    raise ValueError('当前不加载DRACO外部解码器')
                attributes = primitive.get('attributes', {})
                if not isinstance(attributes, dict): raise ValueError('GLB attributes无效')
                index = primitive.get('indices', attributes.get('POSITION'))
                if type(index) is not int or not 0 <= index < len(accessors): raise ValueError('GLB网格索引或POSITION引用无效')
                total += accessors[index]['count']
            mesh_elements.append(total)
        nodes = document.get('nodes', [])
        parents = {}
        for index, node in enumerate(nodes):
            extensions = node.get('extensions', {})
            if not isinstance(extensions, dict) or 'EXT_mesh_gpu_instancing' in extensions:
                raise ValueError('当前GLB预览不接受GPU实例化扩展')
            children = node.get('children', [])
            if not isinstance(children, list) or any(type(child) is not int or not 0 <= child < len(nodes) for child in children):
                raise ValueError('GLB子节点引用无效')
            for child in children:
                if child in parents: raise ValueError('GLB子节点不能重复或属于多个父节点')
                parents[child] = index
            if 'mesh' in node and (type(node['mesh']) is not int or not 0 <= node['mesh'] < len(mesh_elements)):
                raise ValueError('GLB节点网格引用无效')
        scenes = document.get('scenes', [])
        if not isinstance(scenes, list) or not 1 <= len(scenes) <= 32 or any(not isinstance(scene, dict) for scene in scenes):
            raise ValueError('GLB预览需要1到32个可视场景')
        # Bound all scene trees the loader constructs, not only the selected scene.
        draw_elements = instance_count = 0
        for scene in scenes:
            roots = scene.get('nodes', [])
            if not isinstance(roots, list) or any(type(i) is not int or not 0 <= i < len(nodes) for i in roots):
                raise ValueError('GLB场景根节点无效')
            seen = set(); stack = [(index, 0) for index in roots]
            while stack:
                index, depth = stack.pop()
                if index in seen or depth > 128: raise ValueError('GLB场景包含循环、重复节点或嵌套过深')
                seen.add(index); instance_count += 1
                if instance_count > 8192: raise ValueError('GLB场景展开节点超过8192')
                node = nodes[index]
                if 'mesh' in node: draw_elements += mesh_elements[node['mesh']]
                if draw_elements > MAX_DRAW_ELEMENTS: raise ValueError('GLB场景展开后的绘制元素超过200万')
                stack.extend((child, depth + 1) for child in node.get('children', []))
        # Reject disconnected cycles too: unused nodes may be referenced by skins.
        for index in range(len(nodes)):
            seen = set(); cursor = index
            while cursor in parents:
                if cursor in seen or len(seen) > 128: raise ValueError('GLB节点包含循环或嵌套过深')
                seen.add(cursor); cursor = parents[cursor]
        buffers = document.get('buffers', []); views = document.get('bufferViews', [])
        loaded_buffers = {}
        def buffer_bytes(index):
            if index not in loaded_buffers:
                item = buffers[index]
                if item.get('uri'):
                    name = local_dependency(data['entrypoint'], item['uri'])
                    with files_service.open_verified(files[name]) as stream: loaded_buffers[index] = stream.read(MAX_VISUAL_BYTES + 1)
                else: loaded_buffers[index] = binary
            return loaded_buffers[index]
        pixels = 0
        for image in document.get('images', []):
            if 'uri' in image:
                name = local_dependency(data['entrypoint'], image['uri'])
                with files_service.open_verified(files[name]) as stream: payload = stream.read(MAX_VISUAL_BYTES + 1)
            else:
                view = views[image['bufferView']]; offset = view.get('byteOffset', 0)
                payload = buffer_bytes(view['buffer'])[offset:offset + view['byteLength']]
            # Restrict format sniffing itself: unsupported parsers may consume
            # unbounded CPU before Image.open returns a format to inspect.
            with Image.open(BytesIO(payload), formats=('PNG', 'JPEG', 'WEBP')) as decoded:
                width, height = decoded.size
                if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS: raise ValueError('GLB单张纹理超过400万像素')
                pixels += width * height
                if pixels > MAX_TOTAL_IMAGE_PIXELS: raise ValueError('GLB纹理总像素超过1600万')
    except (ValueError, TypeError, KeyError, IndexError, struct.error, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, 'GLB超出当前视觉预览范围：' + str(exc)[:300]) from exc
    prefix = f'/api/resource-files/{resource_id}/versions/{version_id}/content?'
    return {'resource': reference(record), 'format': 'glb', 'entrypoint': data['entrypoint'],
            'files': [{**item, 'url': prefix + urlencode({'path': item['path']})} for item in files.values()],
            'limits': {'file_bytes': MAX_VISUAL_BYTES, 'total_bytes': MAX_VISUAL_BYTES, 'accessor_elements': MAX_ACCESSOR_ELEMENTS,
                       'draw_elements': MAX_DRAW_ELEMENTS, 'image_pixels': MAX_IMAGE_PIXELS, 'total_image_pixels': MAX_TOTAL_IMAGE_PIXELS},
            'limitations': ['GLB视觉预览按glTF的Y向上坐标与米制显示，不代表引擎、物理或控制验证',
                '不接受含动画的GLB；不接入外部解码器、网络纹理或GPU实例化扩展', '完整性与有限静态检查通过后仍需浏览器实际成功加载'],
            'static_profile': inspection['profile']}
