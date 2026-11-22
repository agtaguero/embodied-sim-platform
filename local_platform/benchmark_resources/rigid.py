"""Explicit, conservative conversion of single rigid MJCF objects for composition."""
from copy import deepcopy
import math
import xml.etree.ElementTree as ET

from .files import xml_document

CONVERSION = 'benchmark-rigid-object.v1'


def rigid_object(raw):
    document = xml_document(raw)
    if document.tag != 'mujoco' or any(child.tag not in {'compiler', 'default', 'asset', 'worldbody'} for child in document):
        raise ValueError('自动推物适配只支持独立的刚体 MJCF，不支持外部 include、执行器或全场景配置')
    if any(element.tag in {'include', 'joint', 'freejoint', 'plugin', 'flex', 'composite'} for element in document.iter()):
        raise ValueError('含关节、插件或组合几何的模型需要单独的物理适配')
    world = document.find('worldbody')
    if world is None or len(world) != 1 or world[0].tag != 'body':
        raise ValueError('自动推物适配需要单一物体 body')
    body, height = world[0], .08
    bottom = body.find("site[@name='bottom_site']")
    if bottom is not None:
        coordinates = [float(v) for v in bottom.get('pos', '').split()]
        if len(coordinates) == 3 and all(math.isfinite(v) for v in coordinates) and -.5 <= coordinates[2] < 0:
            height = -coordinates[2]
    # Robosuite assets wrap the physical body in a pose-free container with
    # bounding sites. Remove only this known wrapper; do not flatten transforms.
    children = body.findall('body')
    if children:
        if (len(children) != 1 or set(body.attrib) - {'name'}
                or any(child.tag not in {'body', 'site'} for child in body)):
            raise ValueError('嵌套刚体或带变换的容器需要显式适配')
        body = children[0]
    if (set(body.attrib) - {'name'} or any(child.tag not in {'geom', 'site', 'inertial'} for child in body)
            or not body.findall('geom')):
        raise ValueError('自动推物适配只接受无额外变换、含真实几何的单刚体')
    if not any(g.get('contype', '1') != '0' or g.get('conaffinity', '1') != '0' for g in body.findall('geom')):
        raise ValueError('模型只有视觉几何，缺少可用于推物的碰撞几何')
    body = deepcopy(body)
    body.set('name', 'root')
    body.insert(0, ET.Element('freejoint', name='free'))
    world.clear()
    world.append(body)
    return ET.tostring(document, encoding='utf-8'), height
