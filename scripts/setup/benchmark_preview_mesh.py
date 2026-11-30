"""Bake a bounded static GLB from installed visual geometry with Blender 4.5 LTS.

Run offline in a process with only the selected input directory and a scratch
output directory mounted. The original file and the native simulator stay separate.
"""

import argparse
import hashlib
import json
import math
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
import struct
import zipfile


def check_archive(path):
    with zipfile.ZipFile(path) as archive:
        files = archive.infolist()
        if not files or len(files) > 512 or sum(f.file_size for f in files) > 1024**3:
            raise ValueError("USDZ exceeds the offline conversion budget")
        names = set()
        for file in files:
            name = PurePosixPath(file.filename)
            if (
                name.is_absolute()
                or ".." in name.parts
                or "\\" in file.filename
                or file.flag_bits & 1
                or file.filename in names
            ):
                raise ValueError("Invalid USDZ member")
            names.add(file.filename)


def collada_input(source, scratch):
    """Repair unbound texture slots without changing the original vertices or normals."""
    raw = source.read_bytes()
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("Unexpected entity in visual mesh")
    # Most COLLADA inputs need no repair. Avoid parsing a second copy in that case.
    if not any(b"texcoord=" not in tag for tag in re.findall(rb"<texture\s[^<>]*>", raw)):
        return source, 0
    root = ET.fromstring(raw)
    namespace = root.tag.split("}")[0] + "}"
    bindings = {
        e.get("semantic")
        for e in root.iter(namespace + "bind_vertex_input")
        if e.get("input_semantic") == "TEXCOORD" and e.get("input_set", "0") == "0"
    }
    fixed = 0
    for parent in root.iter():
        for texture in parent.findall(namespace + "texture"):
            if not texture.get("texcoord"):
                if len(bindings) == 1:
                    texture.set("texcoord", next(iter(bindings)))
                elif not bindings and not any(e.get("semantic") == "TEXCOORD" for e in root.iter(namespace + "input")):
                    # No UV coordinates exist. Retain the material and drop the unusable map.
                    parent.remove(texture)
                    ET.SubElement(parent, namespace + "color").text = "0.8 0.8 0.8 1"
                else:
                    raise ValueError("Ambiguous COLLADA UV binding")
                fixed += 1
    ET.register_namespace("", namespace[1:-1])
    normalized = scratch / source.name
    ET.ElementTree(root).write(normalized, encoding="utf-8", xml_declaration=True)
    for image in root.iter(namespace + "image"):
        ref = image.findtext(namespace + "init_from", "")
        if not ref or len(PurePosixPath(ref).parts) != 1 or ":" in ref or "\\" in ref:
            continue
        original = source.parent / ref
        if original.is_file() and not (scratch / ref).exists():
            (scratch / ref).symlink_to(original)
    return normalized, fixed


def convert(source, destination, target_faces, texture_edge):
    import bpy
    from mathutils import Vector

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.filepaths.use_scripts_auto_execute = False
    suffix = source.suffix.lower()
    fixed_uv_slots = 0
    if suffix in {".usd", ".usdz"}:
        if suffix == ".usdz":
            check_archive(source)
        bpy.ops.wm.usd_import(
            filepath=str(source),
            import_visible_only=True,
            import_proxy=False,
            import_render=True,
            import_guide=False,
            support_scene_instancing=False,
            import_textures_mode="IMPORT_PACK",
            import_subdiv=False,
        )
    elif suffix == ".obj":
        bpy.ops.wm.obj_import(filepath=str(source))
    elif suffix == ".dae":
        with tempfile.TemporaryDirectory() as tmp:
            normalized, fixed_uv_slots = collada_input(source, Path(tmp))
            bpy.ops.wm.collada_import(filepath=str(normalized))
            for img in bpy.data.images:
                if img.source == "FILE" and img.has_data and not img.packed_file:
                    img.pack()
    elif suffix == ".stl":
        # STL has no declared axes. The glTF export converts from Blender Z-up to Y-up.
        bpy.ops.wm.stl_import(filepath=str(source), forward_axis="NEGATIVE_Z", up_axis="Y")
    elif suffix == ".glb":
        bpy.ops.import_scene.gltf(filepath=str(source))
    else:
        raise ValueError(f"Unsupported mesh input: {suffix}")
    bpy.context.view_layer.update()
    objects = [
        obj for obj in bpy.context.scene.objects if obj.type == "MESH" and obj.visible_get() and len(obj.data.polygons)
    ]
    if not objects:
        raise ValueError("The input has no visible polygon mesh")
    deps = bpy.context.evaluated_depsgraph_get()
    # Bake the evaluated default pose, including parent transforms and USD units.
    # A copy per instance lets the exporter omit armatures, cameras and animation.
    baked = []
    for obj in objects:
        evaluated = obj.evaluated_get(deps)
        mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=deps)
        mesh.calc_loop_triangles()
        if not mesh.loop_triangles:
            raise ValueError(f"Empty evaluated mesh: {obj.name}")
        baked.append((obj.name, mesh, evaluated.matrix_world.copy(), len(mesh.loop_triangles)))
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    total = sum(row[3] for row in baked)
    visible = []
    for name, mesh, matrix, triangles in baked:
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        obj.matrix_world = matrix
        keep = min(triangles, max(96, round(triangles * target_faces / total)))
        if keep < triangles:
            modifier = obj.modifiers.new("Static display mesh", "DECIMATE")
            modifier.ratio = keep / triangles
            modifier.use_collapse_triangulate = True
        visible.append(obj)
    bpy.context.view_layer.update()
    bounds = [obj.matrix_world @ Vector(p) for obj in visible for p in obj.bound_box]
    low = [min(p[i] for p in bounds) for i in range(3)]
    high = [max(p[i] for p in bounds) for i in range(3)]
    if not all(math.isfinite(x) for x in low + high) or max(b - a for a, b in zip(low, high)) <= 0:
        raise ValueError("Invalid evaluated mesh bounds")
    resized = 0
    for img in bpy.data.images:
        width, height = img.size
        if max(width, height) > texture_edge:
            factor = texture_edge / max(width, height)
            img.scale(max(1, round(width * factor)), max(1, round(height * factor)))
            resized += 1
    result = bpy.ops.export_scene.gltf(
        filepath=str(destination),
        export_format="GLB",
        export_apply=True,
        export_animations=False,
        export_skins=False,
        export_morph=False,
        export_cameras=False,
        export_lights=False,
        export_yup=True,
        export_materials="EXPORT",
        export_image_format="AUTO",
        export_extras=False,
    )
    if result != {"FINISHED"}:
        raise ValueError("Blender could not export the visual geometry")
    raw = destination.read_bytes()
    if len(raw) < 20 or len(raw) > 32 * 1024**2 or raw[:4] != b"glTF":
        raise ValueError("Exported GLB exceeds the viewer's single-file budget or is incomplete")
    doc = json.loads(raw[20 : 20 + struct.unpack_from("<I", raw, 12)[0]])
    if doc.get("animations") or any("uri" in row for row in doc.get("images", []) + doc.get("buffers", [])):
        raise ValueError("Expected a self-contained static GLB")
    prims = [p for mesh in doc["meshes"] for p in mesh["primitives"]]
    access = doc["accessors"]
    vertices = sum(access[p["attributes"]["POSITION"]]["count"] for p in prims)
    faces = sum(access[p["indices"]]["count"] // 3 for p in prims)
    if (
        not 0 < vertices <= 2_000_000
        or not 0 < len(prims) <= 8192
        or faces <= 0
        or sum(a["count"] for a in access) > 4_000_000
    ):
        raise ValueError("Exported mesh exceeds the web viewer geometry budget")
    return dict(
        blender=bpy.app.version_string,
        source_meshes=len(objects),
        source_triangles=total,
        triangles=faces,
        vertices=vertices,
        primitives=len(prims),
        images=len(doc.get("images", [])),
        resized_images=resized,
        fixed_uv_slots=fixed_uv_slots,
        bounds_blender=[low, high],
        bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--triangles", type=int, default=90_000)
    parser.add_argument("--texture-edge", type=int, default=1024)
    args = parser.parse_args()
    if not 96 <= args.triangles <= 500_000 or not 64 <= args.texture_edge <= 2048:
        parser.error("Unsupported offline rendering budget")
    stats = convert(args.source.absolute(), args.destination.absolute(), args.triangles, args.texture_edge)
    args.destination.with_suffix(".json").write_text(json.dumps(stats, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
