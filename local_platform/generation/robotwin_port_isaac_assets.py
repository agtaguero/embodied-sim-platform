"""Author the frozen native Aloha model as USD, without stepping any engine.

The MuJoCo object is a geometry/FK parser here. All 54 source links, including
the loader's positive minimum-mass footprint, remain explicit rigid bodies.
"""
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

from .robotwin_native_ports.assets import read_manifest


def axis_frame(axis):
    """Right-handed joint frame whose positive local Z is the source axis."""
    axis = np.asarray(axis, dtype=float)
    if axis.shape != (3,) or not np.isfinite(axis).all() or np.linalg.norm(axis) < 1e-12:
        raise ValueError('Invalid native joint axis')
    axis = axis / np.linalg.norm(axis)
    cosine = float(axis[2])
    if cosine > 1 - 1e-12:
        return np.eye(3)
    if cosine < -1 + 1e-12:
        return np.diag([1., -1., -1.])
    x, y, z = np.cross([0., 0., 1.], axis)
    skew = np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])
    return np.eye(3) + skew + skew @ skew / (1 + cosine)


def joint_frames(model, data, body_id, joint_id):
    """Return parent/child joint frames, preserving signed axes and pivots."""
    parent = int(model.body_parentid[body_id])
    parent_rotation = data.xmat[parent].reshape(3, 3) if parent else np.eye(3)
    parent_position = data.xpos[parent] if parent else np.zeros(3)
    body_rotation = data.xmat[body_id].reshape(3, 3)
    child_position = model.jnt_pos[joint_id] if joint_id >= 0 else np.zeros(3)
    adjustment = axis_frame(model.jnt_axis[joint_id]) if joint_id >= 0 else np.eye(3)
    parent_position = parent_rotation.T @ (data.xpos[body_id] + body_rotation @ child_position - parent_position)
    return parent_position, parent_rotation.T @ body_rotation @ adjustment, child_position, adjustment


def texture_binding(entry, uv_valid):
    """Only manifest-authorized UV textures; source images are not substitutes."""
    if entry is None or entry.get('texture') is None:
        return None
    if entry.get('missing_source_uv') or not entry.get('uv_count') or not uv_valid:
        raise ValueError('Native textured visual has no valid source UV mapping')
    return entry['texture']


def author(stage, kin, asset_directory):
    from pxr import Gf, PhysxSchema, Sdf, UsdGeom, UsdPhysics, UsdShade, Vt

    model, data = kin.model, kin.data
    manifest, physics, _ = read_manifest(asset_directory, kin.asset_sha)
    links = {link['name']: link for link in physics['links']}
    if len(links) != 54 or len(physics['active_joint_order']) != 38:
        raise ValueError('Unexpected native Aloha link/DOF layout')
    body_ids = {model.body(index).name: index for index in range(1, model.nbody)}
    if set(body_ids) != set(links) | {'block1', 'block2'}:
        raise ValueError('Parser body set differs from the frozen native snapshot')
    data.qpos[kin.q_indices] = 0
    kin.mj.mj_forward(model, data)
    UsdGeom.SetStageMetersPerUnit(stage, 1.)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdPhysics.SetStageKilogramsPerUnit(stage, 1.)
    UsdGeom.Xform.Define(stage, '/World')
    scene = UsdPhysics.Scene.Define(stage, '/World/PhysicsScene')
    scene.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
    scene.CreateGravityMagnitudeAttr(9.81)
    PhysxSchema.PhysxSceneAPI.Apply(scene.GetPrim()).CreateTimeStepsPerSecondAttr(250)

    def quaternion(q):
        return Gf.Quatf(float(q[0]), Gf.Vec3f(*map(float, q[1:])))

    materials = {}
    for name, values in (('native_robot_ground', physics['ground']['material']),
                         ('native_block_table', [.5, .5, 0.])):
        material = UsdShade.Material.Define(stage, '/World/Materials/' + name)
        api = UsdPhysics.MaterialAPI.Apply(material.GetPrim())
        api.CreateStaticFrictionAttr(float(values[0]))
        api.CreateDynamicFrictionAttr(float(values[1]))
        api.CreateRestitutionAttr(float(values[2]))
        materials[name] = material

    def collision(prim, geom_id, mesh):
        UsdPhysics.CollisionAPI.Apply(prim)
        if mesh:
            UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr('convexHull')
        api = PhysxSchema.PhysxCollisionAPI.Apply(prim)
        api.CreateContactOffsetAttr(float(physics['ground']['contact_offset']))
        api.CreateRestOffsetAttr(float(physics['ground']['rest_offset']))
        body = model.body(int(model.geom_bodyid[geom_id])).name
        geom_name = model.geom(geom_id).name
        material = 'native_block_table' if body in {'block1', 'block2'} or geom_name in {'table', 'wall'} else 'native_robot_ground'
        UsdShade.MaterialBindingAPI.Apply(prim).Bind(materials[material], materialPurpose='physics')

    # MuJoCo material names equal prepared visual OBJ basenames. Resolve the
    # exact manifest mapping; never infer an image filename from a mesh name.
    entries = {}
    for entry in manifest['robot_visuals']:
        name = Path(entry['mesh']).stem
        if name in entries and entries[name] != entry:
            # A mesh may be instanced on multiple links; its material is shared.
            keys = ('texture', 'rgba', 'missing_source_uv', 'uv_count')
            if any(entries[name].get(k) != entry.get(k) for k in keys):
                raise ValueError('Instanced native visual has ambiguous material mapping')
        entries[name] = entry
    visual_materials = {}

    def visual_material(geom_id, uv_valid):
        mat_id = int(model.geom_matid[geom_id])
        rgba = model.mat_rgba[mat_id] if mat_id >= 0 else model.geom_rgba[geom_id]
        source_name = model.material(mat_id).name if mat_id >= 0 else ''
        entry = entries.get(source_name)
        texture_file = texture_binding(entry, uv_valid)
        key = (mat_id, geom_id if mat_id < 0 else None, texture_file)
        if key in visual_materials:
            return visual_materials[key]
        material = UsdShade.Material.Define(stage, '/World/Materials/visual_' + str(len(visual_materials)))
        shader = UsdShade.Shader.Define(stage, str(material.GetPath()) + '/Surface')
        shader.CreateIdAttr('UsdPreviewSurface')
        shader.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*map(float, rgba[:3])))
        shader.CreateInput('opacity', Sdf.ValueTypeNames.Float).Set(float(rgba[3]))
        shader.CreateInput('roughness', Sdf.ValueTypeNames.Float).Set(.6)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), 'surface')
        if texture_file:
            reader = UsdShade.Shader.Define(stage, str(material.GetPath()) + '/UV')
            reader.CreateIdAttr('UsdPrimvarReader_float2')
            reader.CreateInput('varname', Sdf.ValueTypeNames.Token).Set('st')
            texture = UsdShade.Shader.Define(stage, str(material.GetPath()) + '/Texture')
            texture.CreateIdAttr('UsdUVTexture')
            texture.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(Path(asset_directory) / texture_file)))
            texture.CreateInput('st', Sdf.ValueTypeNames.Float2).ConnectToSource(reader.ConnectableAPI(), 'result')
            texture.CreateInput('scale', Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*map(float, rgba)))
            shader.GetInput('diffuseColor').ConnectToSource(texture.ConnectableAPI(), 'rgb')
        visual_materials[key] = material
        return material

    def geometry(path, geom_id):
        kind, size = int(model.geom_type[geom_id]), model.geom_size[geom_id]
        uv_valid = False
        if kind == 7:
            geom = UsdGeom.Mesh.Define(stage, path)
            mesh = int(model.geom_dataid[geom_id])
            vertex_start, face_start = int(model.mesh_vertadr[mesh]), int(model.mesh_faceadr[mesh])
            vertices = model.mesh_vert[vertex_start:vertex_start + model.mesh_vertnum[mesh]]
            faces = model.mesh_face[face_start:face_start + model.mesh_facenum[mesh]]
            geom.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(vertices.astype(np.float32)))
            geom.CreateFaceVertexCountsAttr([3] * len(faces))
            geom.CreateFaceVertexIndicesAttr(faces.reshape(-1).tolist())
            geom.CreateSubdivisionSchemeAttr('none')
            uv_start = int(model.mesh_texcoordadr[mesh])
            if uv_start >= 0:
                uv = model.mesh_texcoord[uv_start:uv_start + model.mesh_texcoordnum[mesh]]
                indices = model.mesh_facetexcoord[face_start:face_start + len(faces)].reshape(-1)
                uv_valid = bool(len(uv) and np.all(indices >= 0) and np.all(indices < len(uv)))
                if uv_valid:
                    primvar = UsdGeom.PrimvarsAPI(geom).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.faceVarying)
                    primvar.Set(Vt.Vec2fArray.FromNumpy(uv[indices].astype(np.float32)))
        elif kind in {0, 6}:
            geom = UsdGeom.Cube.Define(stage, path)
            geom.CreateSizeAttr(1.)
            dimensions = size * 2 if kind == 6 else np.r_[size[:2] * 2, .002]
            geom.AddScaleOp().Set(Gf.Vec3f(*map(float, dimensions)))
        elif kind == 5:
            geom = UsdGeom.Cylinder.Define(stage, path)
            geom.CreateRadiusAttr(float(size[0]))
            geom.CreateHeightAttr(float(size[1] * 2))
            geom.CreateAxisAttr('Z')
        elif kind == 2:
            geom = UsdGeom.Sphere.Define(stage, path)
            geom.CreateRadiusAttr(float(size[0]))
        else:
            raise ValueError('Unsupported native Aloha geometry: ' + str(kind))
        scale = geom.GetOrderedXformOps()
        position = model.geom_pos[geom_id].copy()
        rotation = model.geom_quat[geom_id]
        if kind == 0:
            matrix = np.empty(9)
            kin.mj.mju_quat2Mat(matrix, rotation)
            position -= matrix.reshape(3, 3)[:, 2] * .001
        translate, orient = geom.AddTranslateOp(), geom.AddOrientOp()
        translate.Set(Gf.Vec3d(*map(float, position)))
        orient.Set(quaternion(rotation))
        geom.SetXformOpOrder([translate, orient, *scale])
        if model.geom_contype[geom_id] or model.geom_conaffinity[geom_id]:
            collision(geom.GetPrim(), geom_id, kind == 7)
        if model.geom_rgba[geom_id, 3] == 0:
            geom.MakeInvisible()
        else:
            UsdShade.MaterialBindingAPI.Apply(geom.GetPrim()).Bind(visual_material(geom_id, uv_valid))

    UsdGeom.Xform.Define(stage, '/World/Robot')
    paths = {}
    for body_id in range(1, model.nbody):
        name = model.body(body_id).name
        path = '/World/Block' + name[-1] if name in {'block1', 'block2'} else '/World/Robot/' + name
        paths[body_id] = path
        body = UsdGeom.Xform.Define(stage, path)
        body.AddTranslateOp().Set(Gf.Vec3d(*map(float, data.xpos[body_id])))
        body.AddOrientOp().Set(quaternion(data.xquat[body_id]))
        UsdPhysics.RigidBodyAPI.Apply(body.GetPrim())
        PhysxSchema.PhysxRigidBodyAPI.Apply(body.GetPrim()).CreateDisableGravityAttr(False)
        mass = UsdPhysics.MassAPI.Apply(body.GetPrim())
        # The parser preserves the exact frozen native link inertias, including
        # minimum masses supplied by the SAPIEN loader for empty source links.
        mass.CreateMassAttr(float(model.body_mass[body_id]))
        mass.CreateCenterOfMassAttr(Gf.Vec3f(*map(float, model.body_ipos[body_id])))
        mass.CreateDiagonalInertiaAttr(Gf.Vec3f(*map(float, model.body_inertia[body_id])))
        mass.CreatePrincipalAxesAttr(quaternion(model.body_iquat[body_id]))
        for geom_id in range(model.body_geomadr[body_id], model.body_geomadr[body_id] + model.body_geomnum[body_id]):
            geometry(f'{path}/geom_{geom_id}', geom_id)
    for geom_id in range(model.body_geomnum[0]):
        geometry(f'/World/Static/world_geom_{geom_id}', geom_id)

    for body_id, path in paths.items():
        name = model.body(body_id).name
        if name not in links:
            continue
        parent_id = int(model.body_parentid[body_id])
        if model.body_jntnum[body_id] > 1:
            raise ValueError('Native Aloha link has multiple parser joints')
        joint_id = int(model.body_jntadr[body_id]) if model.body_jntnum[body_id] else -1
        kind = int(model.jnt_type[joint_id]) if joint_id >= 0 else None
        if kind not in {None, 2, 3}:
            raise ValueError('Unexpected native Aloha joint type')
        cls = UsdPhysics.RevoluteJoint if kind == 3 else UsdPhysics.PrismaticJoint if kind == 2 else UsdPhysics.FixedJoint
        joint_name = model.joint(joint_id).name if joint_id >= 0 else 'fixed_' + name
        joint = cls.Define(stage, '/World/Robot/Joints/' + joint_name)
        if parent_id:
            joint.CreateBody0Rel().SetTargets([paths[parent_id]])
        joint.CreateBody1Rel().SetTargets([path])
        p0, r0, p1, r1 = joint_frames(model, data, body_id, joint_id)
        q0, q1 = np.empty(4), np.empty(4)
        kin.mj.mju_mat2Quat(q0, r0.ravel())
        kin.mj.mju_mat2Quat(q1, r1.ravel())
        joint.CreateLocalPos0Attr(Gf.Vec3f(*map(float, p0)))
        joint.CreateLocalRot0Attr(quaternion(q0))
        joint.CreateLocalPos1Attr(Gf.Vec3f(*map(float, p1)))
        joint.CreateLocalRot1Attr(quaternion(q1))
        joint.CreateCollisionEnabledAttr(False)
        if not parent_id:
            if name != 'footprint' or kind is not None:
                raise ValueError('Native Aloha fixed root differs')
            UsdPhysics.ArticulationRootAPI.Apply(joint.GetPrim())
            art = PhysxSchema.PhysxArticulationAPI.Apply(joint.GetPrim())
            art.CreateEnabledSelfCollisionsAttr(True)
            art.CreateSolverPositionIterationCountAttr(15)
            art.CreateSolverVelocityIterationCountAttr(1)
        if kind in {2, 3}:
            joint.CreateAxisAttr('Z')
            if model.jnt_limited[joint_id]:
                limits = model.jnt_range[joint_id] if kind == 2 else np.rad2deg(model.jnt_range[joint_id])
                joint.CreateLowerLimitAttr(float(limits[0]))
                joint.CreateUpperLimitAttr(float(limits[1]))
            drive = UsdPhysics.DriveAPI.Apply(joint.GetPrim(), 'linear' if kind == 2 else 'angular')
            scale = np.pi / 180 if kind == 3 else 1.
            values = physics['drive_properties'][joint_name]
            drive.CreateTypeAttr('force')
            drive.CreateStiffnessAttr(float(values['stiffness'] * scale))
            drive.CreateDampingAttr(float(values['damping'] * scale))
            drive.CreateMaxForceAttr(float(values['force_limit']))
    # Explicit original URDF adjacency, including every fixed link. No SRDF
    # exclusions are substituted for the native source collision policy.
    for joint in ET.parse(Path(asset_directory) / 'aloha.urdf').getroot().findall('joint'):
        parent = paths[body_ids[joint.find('parent').get('link')]]
        child = paths[body_ids[joint.find('child').get('link')]]
        UsdPhysics.FilteredPairsAPI.Apply(stage.GetPrimAtPath(parent)).CreateFilteredPairsRel().AddTarget(child)
    return paths
