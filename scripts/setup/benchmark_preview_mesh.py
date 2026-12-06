"""Bake a bounded static GLB from installed visual geometry with Blender 4.5 LTS.

Run offline in a process with only the selected input directory and a scratch
output directory mounted. The original file and the native simulator stay separate.
"""

import argparse
import hashlib
import json
import math
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
import stat
import struct
from urllib.parse import unquote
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


def _localize_collada_images(root, namespace, source, scratch, asset_root):
    mesh_dir = source.parent.resolve(strict=True)
    boundary = asset_root.resolve(strict=True) if asset_root is not None else mesh_dir
    if not source.resolve(strict=True).is_relative_to(boundary):
        raise ValueError("COLLADA mesh is outside its asset root")
    missing = set()
    number = 0
    for parent in root.iter():
        for image in parent.findall(namespace + "image"):
            init = image.find(namespace + "init_from")
            if init is None:
                continue
            ref = init.find(namespace + "ref")
            target = ref if ref is not None else init
            if not target.text or not target.text.strip():
                continue
            uri = unquote(target.text.strip(), errors="strict")
            relative = PurePosixPath(uri)
            if relative.is_absolute() or ":" in uri or chr(92) in uri:
                raise ValueError("Expected a local relative COLLADA texture")
            permitted = boundary
            parts = relative.parts
            if asset_root is None and len(parts) >= 3 and parts[0] == ".." and parts[1].lower() in {"tex", "textures"}:
                permitted = mesh_dir.parent / parts[1]
            original = (mesh_dir / relative).resolve()
            if not original.is_relative_to(permitted):
                raise ValueError("Expected a regular COLLADA image inside the asset root")
            try:
                mode = original.stat().st_mode
            except FileNotFoundError:
                if image.get("id"):
                    missing.add(image.get("id"))
                parent.remove(image)
                continue
            if not stat.S_ISREG(mode):
                raise ValueError("Expected a regular COLLADA image")
            name = f"texture-{number}{original.suffix}"
            (scratch / name).symlink_to(original)
            target.text = name
            number += 1
    return missing


def _drop_missing_maps(root, namespace, missing):
    for profile in root.iter(namespace + "profile_COMMON"):
        # Surface and sampler SIDs are local to this effect profile.
        unavailable = set(missing)
        for reference in ("surface/init_from", "sampler2D/source"):
            tag = "/".join(namespace + part for part in reference.split("/"))
            for param in profile.findall(namespace + "newparam"):
                if (param.findtext(tag) or "").strip() in unavailable:
                    unavailable.add(param.get("sid"))
                    profile.remove(param)
        for parent in profile.iter():
            for texture in parent.findall(namespace + "texture"):
                if texture.get("texture") in unavailable:
                    parent.remove(texture)
                    if not len(parent):
                        ET.SubElement(parent, namespace + "color").text = "0.8 0.8 0.8 1"


def collada_input(source, scratch, asset_root=None):
    """Repair unbound texture slots without changing the original vertices or normals."""
    raw = source.read_bytes()
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("Unexpected entity in visual mesh")
    root = ET.fromstring(raw)
    namespace = root.tag.partition("}")[0] + "}" if root.tag.startswith("{") else ""
    missing = _localize_collada_images(root, namespace, source, scratch, asset_root)
    if missing:
        _drop_missing_maps(root, namespace, missing)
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
    if namespace:
        ET.register_namespace("", namespace[1:-1])
    normalized = scratch / source.name
    ET.ElementTree(root).write(normalized, encoding="utf-8", xml_declaration=True)
    return normalized, fixed


def convert(source, destination, target_faces, texture_edge, asset_root=None):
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
            normalized, fixed_uv_slots = collada_input(source, Path(tmp), asset_root)
            bpy.ops.wm.collada_import(filepath=str(normalized))
            for img in bpy.data.images:
                if img.source == "FILE" and not img.packed_file:
                    img.reload()
                    if not all(img.size):
                        raise ValueError("Blender could not load the referenced COLLADA texture")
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
    if len(baked) > target_faces:
        raise ValueError("Triangle budget cannot preserve every visible mesh")
    available = min(total, target_faces) - len(baked)
    remaining = total - len(baked)
    for name, mesh, matrix, triangles in baked:
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        obj.matrix_world = matrix
        extra = round((triangles - 1) * available / remaining) if remaining else 0
        keep = 1 + extra
        available -= extra
        remaining -= triangles - 1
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
        or not 0 < faces <= target_faces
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
    parser.add_argument("--asset-root", type=Path, help="Root containing the mesh and its relative texture paths")
    parser.add_argument("--triangles", type=int, default=90_000)
    parser.add_argument("--texture-edge", type=int, default=1024)
    args = parser.parse_args()
    if not 96 <= args.triangles <= 500_000 or not 64 <= args.texture_edge <= 2048:
        parser.error("Unsupported offline rendering budget")
    stats = convert(args.source.absolute(), args.destination.absolute(), args.triangles, args.texture_edge, args.asset_root)
    args.destination.with_suffix(".json").write_text(json.dumps(stats, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
