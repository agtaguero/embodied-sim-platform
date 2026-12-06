"""Prepare static visual copies of fixed Benchmark XML models for the web viewer.

The caller supplies a resolver confined to installed component roots and a mesh
encoder. Only files referenced by visible geometry enter the resulting package.
"""

import math
from pathlib import PurePosixPath
import xml.etree.ElementTree as ET

from local_platform.benchmark_resources.files import xml_document


def _keep(parent, tags):
    for node in list(parent):
        if node.tag not in tags:
            parent.remove(node)


def _defaults(document, kind):
    classes = {}

    def collect(node, inherited):
        geom = node.find(kind)
        defaults = dict(inherited)
        if geom is not None:
            defaults.update(geom.attrib)
        classes[node.get("class", "")] = defaults
        for nested in node.findall("default"):
            collect(nested, defaults)

    for node in document.findall("default"):
        collect(node, {})
    return classes


def _visible_geoms(doc, world):
    defaults = _defaults(doc, "geom")
    rows = []

    def visit(body, incoming):
        inherited = body.get("childclass", incoming)
        for node in body:
            if node.tag in {"body", "frame"}:
                visit(node, inherited)
            if node.tag == "geom":
                attrs = {**defaults.get("", {}), **defaults.get(node.get("class", inherited), {}), **node.attrib}
                attrs["class"] = node.get("class", inherited)
                rows.append((body, node, attrs))

    visit(world, "")
    separate = any(a.get("group") == "1" and a.get("contype") == "0" and a.get("class") != "region" for _, _, a in rows)
    visible = []
    for body, node, attrs in rows:
        alpha = float(attrs.get("rgba", "1 1 1 1").split()[-1])
        if (
            alpha == 0
            or attrs.get("class") in {"region", "collision"}
            or (attrs.get("group") == "0" and (separate or "collision" in attrs.get("name", "")))
        ):
            body.remove(node)
            continue
        node.attrib.clear()
        node.attrib.update({k: v for k, v in attrs.items() if k not in {"class", "group"}})
        visible.append((body, node))
    return visible


def _apply_reference(body, geom, mesh):
    # MuJoCo rotates vertices by the conjugate of the normalized refquat.
    q = [float(v) for v in mesh.get("refquat", "1 0 0 0").split()]
    if any(float(v) for v in mesh.get("refpos", "0 0 0").split()):
        raise ValueError("MJCF 的网格参考原点尚未转换")
    if len(q) != 4 or not all(math.isfinite(v) for v in q):
        raise ValueError("网格参考旋转无效")
    if not any(q[1:]):
        if not q[0]:
            raise ValueError("网格参考旋转无效")
        return
    if len(set(map(float, mesh.get("scale", "1 1 1").split()))) != 1:
        raise ValueError("带旋转的非均匀缩放网格尚未转换")
    norm = math.hypot(*q)
    transform = {
        k: geom.attrib.pop(k) for k in ("pos", "quat", "euler", "axisangle", "xyaxes", "zaxis") if k in geom.attrib
    }
    nested = ET.SubElement(body, "body", transform)
    body.remove(geom)
    nested.append(geom)
    geom.set("quat", " ".join(str(x / norm) for x in (q[0], -q[1], -q[2], -q[3])))


def mujoco_copy(raw, stage):
    doc = xml_document(raw)
    world = doc.find("worldbody")
    if doc.tag != "mujoco" or world is None or doc.find(".//include") is not None:
        raise ValueError("缺少独立 MJCF 场景")
    geoms = _visible_geoms(doc, world)
    if not geoms:
        raise ValueError("上游模板缺少可见几何，须在原生场景中实例化")
    asset = doc.find("asset")
    if asset is None:
        asset = ET.SubElement(doc, "asset")
    for kind in ("mesh", "material", "texture"):
        defaults = _defaults(doc, kind)
        for element in asset.findall(kind):
            attrs = {**defaults.get(element.get("class", ""), {}), **element.attrib}
            attrs.pop("class", None)
            element.attrib.clear()
            element.attrib.update(attrs)
    compiler = doc.find("compiler")
    dirs = compiler.attrib if compiler is not None else {}
    meshdir, texturedir = dirs.pop("meshdir", ""), dirs.pop("texturedir", "")
    meshes = {m.get("name", PurePosixPath(m.get("file", "")).stem): m for m in asset.findall("mesh")}
    materials = {g.get("material") for _, g in geoms}
    used_meshes = {g.get("mesh") for _, g in geoms if g.get("mesh")}
    for body, geom in geoms:
        if geom.get("mesh"):
            _apply_reference(body, geom, meshes[geom.get("mesh")])
    used_textures = {m.get("texture") for m in asset.findall("material") if m.get("name") in materials}
    for node in list(asset):
        if node.tag == "mesh" and node.get("name", PurePosixPath(node.get("file", "")).stem) in used_meshes:
            if not node.get("file"):
                raise ValueError("不支持内嵌 MJCF 网格")
            node.set("name", node.get("name", PurePosixPath(node.get("file")).stem))
            node.set("file", stage(node.get("file"), meshdir, "mesh"))
            node.attrib.pop("refquat", None)
            node.attrib.pop("refpos", None)
        elif node.tag == "material" and node.get("name") in materials:
            continue
        elif node.tag == "texture" and node.get("name") in used_textures:
            if node.get("file"):
                converted = stage(node.get("file"), texturedir, "texture")
                if converted:
                    node.set("file", converted)
                    continue
                for mat in asset.findall("material"):
                    if mat.get("texture") == node.get("name"):
                        mat.attrib.pop("texture")
                asset.remove(node)
        else:
            asset.remove(node)
    _keep(doc, {"worldbody", "asset", "compiler"})
    for body in [world, *world.iter("body"), *world.iter("frame")]:
        body.attrib.pop("childclass", None)
        _keep(body, {"geom", "body", "frame"})
    return ET.tostring(doc, encoding="utf-8"), len(geoms)


def urdf_copy(raw, stage):
    doc = xml_document(raw)
    if doc.tag != "robot":
        raise ValueError("缺少 URDF robot")
    _keep(doc, {"material", "link", "joint"})
    for link in doc.findall("link"):
        _keep(link, {"visual"})
    visuals = doc.findall("./link/visual")
    if not visuals:
        raise ValueError("上游 URDF 缺少可见几何")
    for visual in visuals:
        shape = visual.find("geometry")
        if shape is None or len(shape) != 1 or shape[0].tag not in {"mesh", "box", "cylinder", "sphere", "capsule"}:
            raise ValueError("上游 URDF 的视觉类型尚未支持")
        mesh = shape.find("mesh")
        if mesh is not None:
            mesh.set("filename", stage(mesh.attrib["filename"], "", "mesh"))
    for material in doc.iter("material"):
        for texture in material.findall("texture"):
            path = stage(texture.attrib["filename"], "", "texture")
            if path:
                texture.set("filename", path)
            else:
                material.remove(texture)
    return ET.tostring(doc, encoding="utf-8"), len(visuals)
