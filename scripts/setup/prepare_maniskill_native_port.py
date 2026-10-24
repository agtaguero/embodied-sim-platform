#!/usr/bin/env python3
"""Snapshot installed ManiSkill Panda assets and convert visual meshes offline.

Run with the installed ManiSkill Python (trimesh/Pillow). No simulator starts,
no assets are downloaded, and an existing destination is never overwritten.
The resulting manifest is an input to separately validated engine bindings.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(source: Path, destination: Path):
    import numpy as np
    import trimesh

    source = source.resolve(strict=True)
    version = importlib.metadata.version("mani-skill")
    installed = importlib.util.find_spec("mani_skill")
    if version != "3.0.1" or source != Path(installed.origin).resolve().parent:
        raise ValueError("Prepare assets from the installed pinned ManiSkill 3.0.1 package")
    destination.mkdir(parents=True, exist_ok=False)
    robot = source / "assets/robots/panda"
    urdf = robot / "panda_v2.urdf"
    model = ET.parse(urdf).getroot()
    inputs = {}

    def record(path):
        path = path.resolve(strict=True)
        if not path.is_relative_to(source):
            raise ValueError("Asset reference leaves installed ManiSkill source")
        inputs[path.relative_to(source).as_posix()] = digest(path)
        return path

    for name in ("agents/robots/panda/panda.py", "envs/tasks/tabletop/push_cube.py",
                 "utils/scene_builder/table/scene_builder.py", "utils/structs/types.py",
                 "utils/building/actors/common.py", "examples/motionplanning/panda/solutions/push_cube.py"):
        record(source / name)
    record(urdf)
    srdf = record(robot / "panda_v2.srdf")
    shutil.copyfile(srdf, destination / "panda.srdf")

    visual_records = []

    def convert(path, prefix):
        scene = trimesh.load(record(path), force="scene", process=False)
        result = []
        for index, node in enumerate(sorted(scene.graph.nodes_geometry)):
            transform, key = scene.graph[node]
            mesh = scene.geometry[key].copy()
            mesh.apply_transform(transform)
            name = f"{prefix}_{index}"
            # Numeric mesh geometry is exported without executable material hooks.
            obj = trimesh.exchange.obj.export_obj(mesh, include_texture=False, digits=16)
            (destination / (name + ".obj")).write_text(obj)
            material = getattr(mesh.visual, "material", None)
            factor = getattr(material, "baseColorFactor", None)
            color = np.asarray(factor if factor is not None else [255, 255, 255, 255], dtype=float) / 255
            image = getattr(material, "baseColorTexture", None)
            texture = None
            if image is not None:
                texture = name + ".png"
                image.save(destination / texture)
            result.append({"mesh": name + ".obj", "rgba": color.tolist(), "texture": texture,
                           "vertices": len(mesh.vertices), "faces": len(mesh.faces)})
        return result

    for link in model.findall("link"):
        link_name = link.get("name")
        for index, collision in enumerate(link.findall("collision")):
            mesh = collision.find("geometry/mesh")
            if mesh is not None:
                path = record(robot / mesh.get("filename"))
                name = f"collision_{link_name}_{index}{path.suffix}"
                shutil.copyfile(path, destination / name)
                mesh.set("filename", name)
        for index, visual in enumerate(list(link.findall("visual"))):
            mesh = visual.find("geometry/mesh")
            if mesh is None:
                continue
            entries = convert(robot / mesh.get("filename"), f"visual_{link_name}_{index}")
            link.remove(visual)
            for entry in entries:
                copy = deepcopy(visual)
                copy.find("geometry/mesh").set("filename", entry["mesh"])
                material = copy.find("material")
                if material is not None:
                    copy.remove(material)
                material = ET.SubElement(copy, "material", name=Path(entry["mesh"]).stem)
                ET.SubElement(material, "color", rgba=" ".join(map(str, entry["rgba"])))
                link.append(copy)
                visual_records.append({"link": link_name, **entry})
    table = convert(source / "utils/scene_builder/table/assets/table.glb", "table")
    ET.indent(model)
    ET.ElementTree(model).write(destination / "panda.urdf", encoding="unicode")
    files = {path.name: digest(path) for path in sorted(destination.iterdir()) if path.is_file()}
    manifest = {"schema_version": "maniskill-native-port-assets.v1", "source": str(source), "source_version": version,
                "task_id": "PushCube-v1", "robot_id": "panda", "source_files": inputs,
                "files": files, "robot_visuals": visual_records, "table_visuals": table,
                "conversion": "GLB scene transforms baked into OBJ vertices; base-color texture and factor preserved; engine lighting/shading differ"}
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return {"directory": str(destination), "manifest_sha256": digest(destination / "manifest.json"),
            "files": len(files), "source_files": len(inputs)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Installed mani_skill package directory")
    parser.add_argument("--destination", required=True, type=Path, help="New dedicated asset directory")
    arguments = parser.parse_args()
    print(json.dumps(prepare(arguments.source, arguments.destination), sort_keys=True))
