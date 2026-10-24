#!/usr/bin/env python3
"""Freeze pinned RoboTwin Aloha geometry for separately verified engine ports.

Offline conversion with CPU-only physical metadata extraction; no GPU or download.
Existing snapshots are never overwritten.
Run using the installed RoboTwin Python with trimesh/pycollada/Pillow.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

REVISION = 'ea8b21121ebb3cd201ff5b3fe361944ac94eda3f'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def native_physics(urdf):
    """Read the installed URDF loader's actual defaults using CPU physics only."""
    import tempfile
    import importlib.metadata
    import sapien
    from sapien.physx import PhysxCpuSystem
    root = ET.parse(urdf).getroot()
    for link in root.findall('link'):
        for visual in list(link.findall('visual')):
            link.remove(visual)
    for mesh in root.findall('.//mesh'):
        mesh.set('filename', str((urdf.parent / mesh.get('filename')).resolve(strict=True)))
    # Native Robot.load has no explicit SRDF and its sibling .srdf is absent.
    if urdf.with_suffix('.srdf').exists():
        raise ValueError('Native automatic SRDF behavior changed')
    scene = sapien.Scene([PhysxCpuSystem()])
    ground = scene.add_ground(0, render=False)
    ground_shape = ground.components[0].collision_shapes[0]
    ground_physics = {'material':[ground_shape.physical_material.static_friction,
                                 ground_shape.physical_material.dynamic_friction,
                                 ground_shape.physical_material.restitution],
                      'contact_offset':ground_shape.contact_offset, 'rest_offset':ground_shape.rest_offset}
    with tempfile.TemporaryDirectory(prefix='robotwin-port-physics-') as temporary:
        path = Path(temporary) / 'physics.urdf'
        ET.ElementTree(root).write(path, encoding='unicode')
        loader = scene.create_urdf_loader()
        loader.fix_root_link = True
        robot = loader.load(str(path))
        drives = {}
        for joint in robot.get_active_joints():
            joint.set_drive_property(stiffness=1000, damping=200)
            drives[joint.name] = {'stiffness':joint.stiffness, 'damping':joint.damping,
                                  'force_limit':joint.force_limit, 'mode':joint.drive_mode}
        links = []
        for link in robot.get_links():
            links.append({'name':link.name, 'mass':link.mass, 'principal_inertia':link.inertia.tolist(),
                          'cmass_pose_wxyz':[*link.cmass_local_pose.p.tolist(), *link.cmass_local_pose.q.tolist()],
                          'collision_shapes':[{'type':type(shape).__name__,
                            'pose_wxyz':[*shape.local_pose.p.tolist(), *shape.local_pose.q.tolist()],
                            'material':[shape.physical_material.static_friction, shape.physical_material.dynamic_friction,
                                        shape.physical_material.restitution],
                            'groups':list(shape.collision_groups), 'contact_offset':shape.contact_offset,
                            'rest_offset':shape.rest_offset} for shape in link.collision_shapes]})
        joints = [{'name':joint.name, 'type':joint.type, 'parent':joint.parent_link.name if joint.parent_link else None,
                   'child':joint.child_link.name, 'limits':joint.limits.tolist(),
                   'pose_in_parent_wxyz':[*joint.pose_in_parent.p.tolist(), *joint.pose_in_parent.q.tolist()],
                   'pose_in_child_wxyz':[*joint.pose_in_child.p.tolist(), *joint.pose_in_child.q.tolist()]}
                  for joint in robot.get_joints()]
        return {'sapien_version':importlib.metadata.version('sapien'), 'cpu_only_no_render_system':True,
                'ground':ground_physics, 'links':links, 'joints':joints, 'drive_properties':drives,
                'active_joint_order':[joint.name for joint in robot.get_active_joints()],
                'srdf_applied':False, 'note':'Actual loader mass/inertia/default robot contact material; visual records omitted only during this CPU extraction'}


def prepare(source, destination):
    import numpy as np
    import trimesh
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=no'], text=True)
    if revision != REVISION or dirty:
        raise ValueError('Expected the clean pinned RoboTwin checkout')
    robot = source / 'assets/embodiments/aloha-agilex'
    original = robot / 'urdf/arx5_description_isaac.urdf'
    inputs = {}

    def record(path):
        path = Path(path).resolve(strict=True)
        if not path.is_relative_to(source) or not path.is_file():
            raise ValueError('Asset reference leaves pinned RoboTwin source')
        inputs[path.relative_to(source).as_posix()] = digest(path)
        return path

    for name in ('envs/stack_blocks_two.py', 'envs/_base_task.py', 'envs/robot/robot.py',
                 'envs/utils/create_actor.py', 'envs/utils/actor_utils.py', 'env_cfg/task_config/demo_clean.yml',
                 'env_cfg/task_config/_camera_config.yml'):
        record(source / name)
    record(original)
    record(robot / 'config.yml')
    srdf = record(robot / 'srdf/arx5_description_isaac.srdf')
    model = ET.parse(original).getroot()
    # Resolve every DAE image before a mesh loader sees it, and freeze the bytes.
    mesh_paths = {record(original.parent / node.get('filename')) for node in model.findall('.//mesh')}
    for path in mesh_paths:
        if path.suffix.lower() == '.dae':
            xml = ET.parse(path).getroot()
            for node in xml.findall('.//{*}library_images/{*}image/{*}init_from'):
                ref = (node.text or '').strip()
                if not ref or '://' in ref or Path(ref).is_absolute():
                    raise ValueError('DAE image must be a local relative file')
                record(path.parent / ref)
    physics = native_physics(original)
    destination.mkdir(parents=True, exist_ok=False)
    (destination / 'native-physics.json').write_text(json.dumps(physics, sort_keys=True, indent=2)+'\n')
    shutil.copyfile(srdf, destination / 'aloha.srdf')
    shutil.copyfile(robot / 'config.yml', destination / 'embodiment.yml')
    converted, visuals = {}, []

    def convert(path):
        path = record(path)
        if path in converted:
            return converted[path]
        scene = trimesh.load(path, force='scene', process=False)
        entries = []
        prefix = 'visual_' + hashlib.sha256(str(path.relative_to(source)).encode()).hexdigest()[:12]
        for index, node in enumerate(sorted(scene.graph.nodes_geometry)):
            transform, key = scene.graph[node]
            mesh = scene.geometry[key].copy()
            mesh.apply_transform(transform)
            name = f'{prefix}_{index}'
            # Keep source UV/face indices. Material bindings are frozen below,
            # so remove only OBJ material directives (never texture coordinates).
            obj = trimesh.exchange.obj.export_obj(mesh, include_texture=True, write_texture=False, digits=16)
            obj = '\n'.join(line for line in obj.splitlines()
                            if not line.startswith(('mtllib ', 'usemtl '))) + '\n'
            (destination / (name + '.obj')).write_text(obj)
            material = getattr(mesh.visual, 'material', None)
            factor = getattr(material, 'baseColorFactor', None)
            if factor is None:
                factor = getattr(material, 'diffuse', [255,255,255,255])
            color = np.asarray(factor, dtype=float) / 255
            image = getattr(material, 'baseColorTexture', None)
            if image is None:
                image = getattr(material, 'image', None)
            texture = None
            source_image = None
            missing_source_uv = False
            if image is not None:
                uv = np.asarray(getattr(mesh.visual, 'uv', None))
                uv_lines = [line for line in obj.splitlines() if line.startswith('vt ')]
                faces = [line.split()[1:] for line in obj.splitlines() if line.startswith('f ')]
                missing_source_uv = uv.shape == () and uv.item() is None
                if not missing_source_uv and (uv.shape != (len(mesh.vertices), 2) or not np.isfinite(uv).all()
                        or len(uv_lines) != len(uv)
                        or any(len(part.split('/')) < 2 or not part.split('/')[1]
                               for face in faces for part in face)):
                    raise ValueError(f'Native image texture requires preserved vertex UV coordinates: {path.name}/{node}, uv={uv.shape}, vertices={len(mesh.vertices)}, exported={len(uv_lines)}')
                source_image = name + '.png'
                image.save(destination / source_image)
                texture = None if missing_source_uv else source_image
            entries.append({'mesh': name + '.obj', 'rgba': color.tolist(), 'texture': texture,
                            'source_mesh': path.relative_to(source).as_posix(), 'source_node': node,
                            'source_image':source_image, 'missing_source_uv':missing_source_uv,
                            'applied_material':'baseColor_only' if missing_source_uv else 'source_color_and_uv_texture',
                            'uv_count': sum(line.startswith('vt ') for line in obj.splitlines()),
                            'vertices': len(mesh.vertices), 'faces': len(mesh.faces)})
        if not entries:
            raise ValueError('Native visual mesh is empty')
        converted[path] = entries
        return entries

    for link in model.findall('link'):
        for index, collision in enumerate(link.findall('collision')):
            node = collision.find('geometry/mesh')
            if node is not None:
                path = record(original.parent / node.get('filename'))
                if path.suffix.lower() != '.stl':
                    raise ValueError('Expected exact STL robot collision geometry')
                name = 'collision_' + digest(path)[:16] + '.stl'
                if not (destination / name).exists():
                    shutil.copyfile(path, destination / name)
                node.set('filename', name)
        for visual in list(link.findall('visual')):
            node = visual.find('geometry/mesh')
            if node is None:
                continue
            entries = convert(original.parent / node.get('filename'))
            link.remove(visual)
            for entry in entries:
                copy = deepcopy(visual)
                copy.find('geometry/mesh').set('filename', entry['mesh'])
                old = copy.find('material')
                if old is not None:
                    copy.remove(old)
                material = ET.SubElement(copy, 'material', name=Path(entry['mesh']).stem)
                ET.SubElement(material, 'color', rgba=' '.join(map(str, entry['rgba'])))
                link.append(copy)
                visuals.append({'link': link.get('name'), **entry})
    ET.indent(model)
    ET.ElementTree(model).write(destination / 'aloha.urdf', encoding='unicode')
    if any(digest(source / name) != sha for name, sha in inputs.items()):
        raise ValueError('Original asset changed during snapshot conversion')
    manifest = {'schema_version': 'robotwin-native-port-assets.v1', 'source_revision': revision,
                'task_id': 'stack_blocks_two', 'task_config': 'clean', 'robot_id': 'aloha-agilex',
                'source_files': inputs, 'files': {p.name:digest(p) for p in sorted(destination.iterdir()) if p.is_file()},
                'robot_visuals': visuals,
                'conversion': 'DAE scene transforms baked into OBJ; source colors/textures frozen; engine shading differs',
                'srdf_scope': 'preserved planner metadata; original SAPIEN loader does not apply these pairs to dynamics'}
    (destination / 'manifest.json').write_text(json.dumps(manifest,sort_keys=True,indent=2)+'\n')
    return {'directory':str(destination),'manifest_sha256':digest(destination/'manifest.json'),
            'files':len(manifest['files']),'source_files':len(inputs),'visual_instances':len(visuals)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True,type=Path)
    parser.add_argument('--destination',required=True,type=Path)
    args=parser.parse_args()
    print(json.dumps(prepare(args.source,args.destination),sort_keys=True))
