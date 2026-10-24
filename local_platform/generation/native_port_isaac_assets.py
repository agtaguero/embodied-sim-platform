"""Author original Panda task geometry and inertias as a PhysX USD scene.

MuJoCo supplies parsed mesh/kinematic data only; this module never advances it.
Massless fixed coordinate frames are retained in kinematics, not fake rigid bodies.
"""
from pathlib import Path

import numpy as np

from .native_ports.assets import read_manifest


def texture_bindings(asset_directory, expected_sha256):
    """Read only explicit, freshly verified visual texture declarations.

    None means no texture, even if a same-stem PNG happens to exist beside the
    snapshot. This map is used directly when authoring each USD material.
    """
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise ValueError("Native PhysX visuals require a frozen asset manifest")
    manifest, _ = read_manifest(asset_directory, expected_sha256)
    directory = Path(asset_directory).resolve(strict=True)
    bindings = {}
    for entry in (*manifest["robot_visuals"], *manifest["table_visuals"]):
        name = Path(entry["mesh"]).stem
        texture = directory / entry["texture"] if entry.get("texture") is not None else None
        if name in bindings and bindings[name] != texture:
            raise ValueError("Native visual material has conflicting explicit textures")
        bindings[name] = texture
    return bindings


def author(stage, kin, asset_directory, expected_sha256):
    textures = texture_bindings(asset_directory, expected_sha256)
    from pxr import Gf, PhysxSchema, Sdf, UsdGeom, UsdPhysics, UsdShade, Vt
    model, data = kin.model, kin.data
    data.qpos[:9] = 0
    kin.mj.mj_forward(model, data)
    UsdGeom.SetStageMetersPerUnit(stage, 1.)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.Xform.Define(stage, "/World")
    scene = UsdPhysics.Scene.Define(stage, "/World/PhysicsScene")
    scene.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
    scene.CreateGravityMagnitudeAttr(9.81)
    PhysxSchema.PhysxSceneAPI.Apply(scene.GetPrim()).CreateTimeStepsPerSecondAttr(100)

    def quaternion(q):
        return Gf.Quatf(float(q[0]), Gf.Vec3f(*map(float, q[1:])))

    materials = {}
    for name, friction in (("default", .3), ("gripper", 2.)):
        material = UsdShade.Material.Define(stage, "/World/Materials/" + name)
        physics = UsdPhysics.MaterialAPI.Apply(material.GetPrim())
        physics.CreateStaticFrictionAttr(friction)
        physics.CreateDynamicFrictionAttr(friction)
        physics.CreateRestitutionAttr(0.)
        materials[name] = material

    def collision(prim, finger=False, mesh=False):
        UsdPhysics.CollisionAPI.Apply(prim)
        if mesh:
            UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr("convexHull")
        physics = PhysxSchema.PhysxCollisionAPI.Apply(prim)
        physics.CreateContactOffsetAttr(.02)
        physics.CreateRestOffsetAttr(0.)
        UsdShade.MaterialBindingAPI.Apply(prim).Bind(materials["gripper" if finger else "default"], materialPurpose="physics")

    visual_materials = {}

    def visual_material(geom_id):
        mat_id = int(model.geom_matid[geom_id])
        rgba = model.mat_rgba[mat_id] if mat_id >= 0 else model.geom_rgba[geom_id]
        name = f"visual_{mat_id}" if mat_id >= 0 else f"geom_{geom_id}"
        if name in visual_materials:
            return visual_materials[name]
        material = UsdShade.Material.Define(stage, "/World/Materials/" + name)
        shader = UsdShade.Shader.Define(stage, str(material.GetPath()) + "/Surface")
        shader.CreateIdAttr("UsdPreviewSurface")
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*map(float, rgba[:3])))
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(.6)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        source_name = model.material(mat_id).name if mat_id >= 0 else ""
        if source_name and source_name not in textures:
            raise ValueError("Native visual material is absent from the frozen manifest")
        texture_path = textures[source_name] if source_name else None
        if texture_path is not None:
            reader = UsdShade.Shader.Define(stage, str(material.GetPath()) + "/UV")
            reader.CreateIdAttr("UsdPrimvarReader_float2")
            reader.CreateInput("varname", Sdf.ValueTypeNames.Token).Set("st")
            texture = UsdShade.Shader.Define(stage, str(material.GetPath()) + "/Texture")
            texture.CreateIdAttr("UsdUVTexture")
            texture.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(texture_path)))
            texture.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(reader.ConnectableAPI(), "result")
            texture.CreateInput("scale", Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*map(float, rgba)))
            shader.GetInput("diffuseColor").ConnectToSource(texture.ConnectableAPI(), "rgb")
        visual_materials[name] = material
        return material

    def geometry(path, geom_id, *, position=None, rotation=None):
        kind, size = int(model.geom_type[geom_id]), model.geom_size[geom_id]
        if kind == 7:
            geom = UsdGeom.Mesh.Define(stage, path)
            mesh = int(model.geom_dataid[geom_id])
            vertex_start, face_start = int(model.mesh_vertadr[mesh]), int(model.mesh_faceadr[mesh])
            vertices = model.mesh_vert[vertex_start:vertex_start + model.mesh_vertnum[mesh]]
            faces = model.mesh_face[face_start:face_start + model.mesh_facenum[mesh]]
            geom.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(vertices.astype(np.float32)))
            geom.CreateFaceVertexCountsAttr([3] * len(faces))
            geom.CreateFaceVertexIndicesAttr(faces.reshape(-1).tolist())
            geom.CreateSubdivisionSchemeAttr("none")
            uv_start = int(model.mesh_texcoordadr[mesh])
            if uv_start >= 0:
                uv = model.mesh_texcoord[uv_start:uv_start + model.mesh_texcoordnum[mesh]]
                uv_indices = model.mesh_facetexcoord[face_start:face_start + len(faces)].reshape(-1)
                if np.all(uv_indices >= 0) and np.all(uv_indices < len(uv)):
                    primvar = UsdGeom.PrimvarsAPI(geom).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.faceVarying)
                    primvar.Set(Vt.Vec2fArray.FromNumpy(uv[uv_indices].astype(np.float32)))
        elif kind == 6:
            geom = UsdGeom.Cube.Define(stage, path)
            geom.CreateSizeAttr(1.)
            geom.AddScaleOp().Set(Gf.Vec3f(*map(float, size * 2)))
        elif kind == 5:
            geom = UsdGeom.Cylinder.Define(stage, path)
            geom.CreateRadiusAttr(float(size[0])); geom.CreateHeightAttr(float(size[1]*2)); geom.CreateAxisAttr("Z")
        elif kind == 0:
            geom = UsdGeom.Cube.Define(stage, path)
            geom.CreateSizeAttr(1.)
            geom.AddScaleOp().Set(Gf.Vec3f(float(size[0]*2), float(size[1]*2), .002))
        else:
            raise ValueError("Unsupported native asset geometry type: " + str(kind))
        scale = geom.GetOrderedXformOps()
        pos = np.array(model.geom_pos[geom_id] if position is None else position, copy=True)
        quat = model.geom_quat[geom_id] if rotation is None else rotation
        if kind == 0:
            # The finite floor's top, not its centre, is the source plane.
            rotation_matrix = np.empty(9)
            kin.mj.mju_quat2Mat(rotation_matrix, quat)
            pos -= rotation_matrix.reshape(3, 3)[:, 2] * .001
        translate = geom.AddTranslateOp(); translate.Set(Gf.Vec3d(*map(float, pos)))
        orient = geom.AddOrientOp(); orient.Set(quaternion(quat))
        geom.SetXformOpOrder([translate, orient, *scale])
        collide = bool(model.geom_contype[geom_id] or model.geom_conaffinity[geom_id])
        if collide:
            body = model.body(int(model.geom_bodyid[geom_id])).name
            collision(geom.GetPrim(), finger=body in {"panda_leftfinger", "panda_rightfinger"}, mesh=kind == 7)
        if model.geom_rgba[geom_id, 3] == 0:
            geom.MakeInvisible()
        else:
            UsdShade.MaterialBindingAPI.Apply(geom.GetPrim()).Bind(visual_material(geom_id))
        return geom

    robot = UsdGeom.Xform.Define(stage, "/World/Robot")
    UsdPhysics.ArticulationRootAPI.Apply(robot.GetPrim())
    art = PhysxSchema.PhysxArticulationAPI.Apply(robot.GetPrim())
    art.CreateEnabledSelfCollisionsAttr(True)
    art.CreateSolverPositionIterationCountAttr(15)
    art.CreateSolverVelocityIterationCountAttr(1)
    paths = {}
    for body_id in range(1, model.nbody):
        name = model.body(body_id).name
        dynamic = model.body_mass[body_id] > 0 and name != "table_visual"
        path = "/World/Cube" if name == "cube" else ("/World/Robot/" if dynamic else "/World/Static/") + name
        body = UsdGeom.Xform.Define(stage, path)
        body.AddTranslateOp().Set(Gf.Vec3d(*map(float, data.xpos[body_id])))
        body.AddOrientOp().Set(quaternion(data.xquat[body_id]))
        if dynamic:
            paths[body_id] = path
            UsdPhysics.RigidBodyAPI.Apply(body.GetPrim())
            PhysxSchema.PhysxRigidBodyAPI.Apply(body.GetPrim()).CreateDisableGravityAttr(name != "cube")
            mass = UsdPhysics.MassAPI.Apply(body.GetPrim())
            mass.CreateMassAttr(float(model.body_mass[body_id]))
            mass.CreateCenterOfMassAttr(Gf.Vec3f(*map(float, model.body_ipos[body_id])))
            mass.CreateDiagonalInertiaAttr(Gf.Vec3f(*map(float, model.body_inertia[body_id])))
            mass.CreatePrincipalAxesAttr(quaternion(model.body_iquat[body_id]))
        for geom_id in range(model.body_geomadr[body_id], model.body_geomadr[body_id] + model.body_geomnum[body_id]):
            geometry(f"{path}/geom_{geom_id}", geom_id)
    for geom_id in range(model.body_geomnum[0]):
        geometry(f"/World/Static/world_geom_{geom_id}", geom_id)

    for body_id, path in paths.items():
        if model.body(body_id).name == "cube":
            continue
        parent_id = int(model.body_parentid[body_id])
        while parent_id and parent_id not in paths:
            parent_id = int(model.body_parentid[parent_id])
        joint_id = int(model.body_jntadr[body_id]) if model.body_jntnum[body_id] else -1
        kind = int(model.jnt_type[joint_id]) if joint_id >= 0 else None
        cls = UsdPhysics.RevoluteJoint if kind == 3 else UsdPhysics.PrismaticJoint if kind == 2 else UsdPhysics.FixedJoint
        name = model.joint(joint_id).name if joint_id >= 0 else "fixed_" + model.body(body_id).name
        joint = cls.Define(stage, "/World/Robot/" + name)
        if parent_id:
            joint.CreateBody0Rel().SetTargets([paths[parent_id]])
        joint.CreateBody1Rel().SetTargets([path])
        parent_rotation = data.xmat[parent_id].reshape(3, 3) if parent_id else np.eye(3)
        parent_position = data.xpos[parent_id] if parent_id else np.zeros(3)
        relative_pos = parent_rotation.T @ (data.xpos[body_id] - parent_position)
        relative_rotation = parent_rotation.T @ data.xmat[body_id].reshape(3, 3)
        adjustment = np.eye(3)
        axis_name = "Z"
        if kind == 2:
            axis = model.jnt_axis[joint_id]
            if not np.array_equal(np.abs(axis), [0, 1, 0]):
                raise ValueError("Panda finger must be a Y-axis slider")
            axis_name = "Y"
            if axis[1] < 0:
                adjustment = np.diag([1., -1., -1.])
        q0, q1 = np.empty(4), np.empty(4)
        kin.mj.mju_mat2Quat(q0, (relative_rotation @ adjustment).ravel())
        kin.mj.mju_mat2Quat(q1, adjustment.ravel())
        joint.CreateLocalPos0Attr(Gf.Vec3f(*map(float, relative_pos)))
        joint.CreateLocalRot0Attr(quaternion(q0))
        joint.CreateLocalPos1Attr(Gf.Vec3f(0, 0, 0))
        joint.CreateLocalRot1Attr(quaternion(q1))
        joint.CreateCollisionEnabledAttr(True)
        if kind in {2, 3}:
            joint.CreateAxisAttr(axis_name)
            limits = model.jnt_range[joint_id] if kind == 2 else np.rad2deg(model.jnt_range[joint_id])
            joint.CreateLowerLimitAttr(float(limits[0])); joint.CreateUpperLimitAttr(float(limits[1]))
            drive = UsdPhysics.DriveAPI.Apply(joint.GetPrim(), "linear" if kind == 2 else "angular")
            # USD angular drives use force/degree; PhysX tensors use force/rad.
            gain_scale = np.pi / 180 if kind == 3 else 1.
            drive.CreateTypeAttr("force")
            drive.CreateStiffnessAttr(1000. * gain_scale)
            drive.CreateDampingAttr(100. * gain_scale)
            drive.CreateMaxForceAttr(100.)
    for signature in model.exclude_signature:
        first, second = int(signature) >> 16, int(signature) & 0xffff
        if first in paths and second in paths:
            UsdPhysics.FilteredPairsAPI.Apply(stage.GetPrimAtPath(paths[first])).CreateFilteredPairsRel().AddTarget(paths[second])
    return paths
