"""CPU authoring checks; no SimulationApp, rendering or physics stepping."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import numpy as np
import pytest

from local_platform.generation.robotwin_port_isaac_assets import axis_frame, texture_binding


@pytest.mark.parametrize('axis', [(1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1),(1,2,3)])
def test_joint_frame_preserves_positive_signed_axis(axis):
    rotation = axis_frame(axis)
    np.testing.assert_allclose(rotation[:,2],np.asarray(axis)/np.linalg.norm(axis),atol=1e-14)
    np.testing.assert_allclose(rotation.T@rotation,np.eye(3),atol=1e-14)
    assert np.linalg.det(rotation)==pytest.approx(1.)


@pytest.mark.parametrize('axis',[(0,0,0),(float('nan'),0,1),(1,2)])
def test_invalid_native_axes_are_rejected(axis):
    with pytest.raises(ValueError):axis_frame(axis)


def test_existing_source_image_without_uv_is_not_bound_as_a_texture():
    fallback={'source_image':'present.png','texture':None,'missing_source_uv':True,'uv_count':0}
    assert texture_binding(fallback,False) is None
    with pytest.raises(ValueError):texture_binding(dict(fallback,texture='present.png'),False)
    mapped={'texture':'mapped.png','missing_source_uv':False,'uv_count':12}
    assert texture_binding(mapped,True)=='mapped.png'
    with pytest.raises(ValueError):texture_binding(mapped,False)


def test_real_frozen_aloha_usd_authorship_without_simulation():
    root=Path(__file__).resolve().parents[1]
    runtime=root/'.runtimes/envs/isaaclab'
    snapshot=root/'.runtimes/assets/generation-native-ports/robotwin-aloha-stack-v6'
    if not runtime.exists() or not snapshot.exists():
        pytest.skip('Pinned Isaac USD libraries and original Aloha snapshot are not installed')
    cache=runtime/'lib/python3.12/site-packages/isaacsim/extscache'
    usd=next(cache.glob('omni.usd.libs-*'))
    schema=next(cache.glob('omni.usd.schema.physx-*'))
    python=runtime/'bin/python'
    base=subprocess.check_output([str(python),'-c','import sys;print(sys.base_prefix)'],text=True).strip()
    environment=dict(os.environ,PYTHONPATH=os.pathsep.join(map(str,(usd,schema,root))),
                     LD_LIBRARY_PATH=os.pathsep.join(map(str,(Path(base)/'lib',usd/'bin',schema/'bin'))),
                     OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
    code=textwrap.dedent('''
        import json,sys
        from pathlib import Path
        import numpy as np
        from pxr import Plug
        Plug.Registry().RegisterPlugins(sys.argv[2]+'/plugins/*/resources/plugInfo.json')
        from pxr import Usd,UsdPhysics,PhysxSchema,UsdGeom,UsdShade
        from local_platform.generation.robotwin_native_ports.mujoco_engine import MujocoEngine
        from local_platform.generation.robotwin_native_ports.assets import read_manifest
        from local_platform.generation.robotwin_port_isaac_assets import author
        directory=Path(sys.argv[1]);manifest,physics,sha=read_manifest(directory)
        order=physics['active_joint_order']
        metadata={'profile':{'joint_order':['entity0:'+j for j in order],'tcp_frame':{}}}
        arrays={'obs__joint_position':np.zeros((1,38)),'obs__joint_velocity':np.zeros((1,38)),
                'state__robot_base_pose_wxyz':np.array([[[.15,-.6,.03,.9238795325,0,0,.3826834324]]]),
                'state__object_pose_world_wxyz':np.array([[[.2,0,.765,1,0,0,0],[-.2,0,.765,1,0,0,0]]]),
                'state__object_velocity_world':np.zeros((1,2,6))}
        kin=MujocoEngine(directory,metadata,arrays,sha,rgb=False)
        kin.step=lambda *a,**k:(_ for _ in ()).throw(AssertionError('Author must not advance MuJoCo'))
        stage=Usd.Stage.CreateInMemory();paths=author(stage,kin,directory)
        assert len(paths)==56 and kin.data.time==0 and kin.steps==0
        assert paths[kin.model.body('block1').id]=='/World/Block1'
        assert paths[kin.model.body('block2').id]=='/World/Block2'
        scene=stage.GetPrimAtPath('/World/PhysicsScene')
        assert PhysxSchema.PhysxSceneAPI(scene).GetTimeStepsPerSecondAttr().Get()==250
        roots=[p for p in stage.Traverse() if p.HasAPI(UsdPhysics.ArticulationRootAPI)]
        assert len(roots)==1 and roots[0].IsA(UsdPhysics.FixedJoint)
        fixed=UsdPhysics.FixedJoint(roots[0]);assert not fixed.GetBody0Rel().GetTargets()
        assert str(fixed.GetBody1Rel().GetTargets()[0])=='/World/Robot/footprint'
        articulation=PhysxSchema.PhysxArticulationAPI(roots[0])
        assert articulation.GetSolverPositionIterationCountAttr().Get()==15
        assert articulation.GetSolverVelocityIterationCountAttr().Get()==1
        for link in physics['links']:
            body_id=kin.model.body(link['name']).id;prim=stage.GetPrimAtPath(paths[body_id])
            assert prim.HasAPI(UsdPhysics.RigidBodyAPI)
            assert PhysxSchema.PhysxRigidBodyAPI(prim).GetDisableGravityAttr().Get() is False
            mass=UsdPhysics.MassAPI(prim)
            np.testing.assert_allclose(mass.GetMassAttr().Get(),link['mass'],rtol=1e-6)
            np.testing.assert_allclose(mass.GetCenterOfMassAttr().Get(),kin.model.body_ipos[body_id],atol=1e-7)
            np.testing.assert_allclose(mass.GetDiagonalInertiaAttr().Get(),kin.model.body_inertia[body_id],rtol=1e-6)
        def rotation(q):
            matrix=np.empty(9);kin.mj.mju_quat2Mat(matrix,np.r_[q.GetReal(),q.GetImaginary()])
            return matrix.reshape(3,3)
        for prim in stage.Traverse():
            if not prim.IsA(UsdPhysics.Joint):continue
            joint=UsdPhysics.Joint(prim)
            parent=joint.GetBody0Rel().GetTargets();child=joint.GetBody1Rel().GetTargets()[0]
            child_id=kin.model.body(str(child).rsplit('/',1)[-1]).id
            parent_id=kin.model.body(str(parent[0]).rsplit('/',1)[-1]).id if parent else 0
            pr=kin.data.xmat[parent_id].reshape(3,3);cr=kin.data.xmat[child_id].reshape(3,3)
            pp=kin.data.xpos[parent_id]+pr@np.asarray(joint.GetLocalPos0Attr().Get())
            cp=kin.data.xpos[child_id]+cr@np.asarray(joint.GetLocalPos1Attr().Get())
            np.testing.assert_allclose(pp,cp,atol=2e-7)
            np.testing.assert_allclose(pr@rotation(joint.GetLocalRot0Attr().Get()),cr@rotation(joint.GetLocalRot1Attr().Get()),atol=3e-7)
        joints=[p for p in stage.Traverse() if p.IsA(UsdPhysics.RevoluteJoint) or p.IsA(UsdPhysics.PrismaticJoint)]
        assert len(joints)==38 and {p.GetName() for p in joints}==set(order)
        for prim in joints:
            model_joint=kin.model.joint(prim.GetName());kind=int(model_joint.type[0]);joint=UsdPhysics.Joint(prim)
            drive=UsdPhysics.DriveAPI(prim,'linear' if kind==2 else 'angular')
            scale=1 if kind==2 else np.pi/180
            np.testing.assert_allclose([drive.GetStiffnessAttr().Get(),drive.GetDampingAttr().Get()],[1000*scale,200*scale],rtol=1e-6)
            assert drive.GetMaxForceAttr().Get()==np.finfo(np.float32).max
            typed=UsdPhysics.PrismaticJoint(prim) if kind==2 else UsdPhysics.RevoluteJoint(prim)
            assert typed.GetAxisAttr().Get()=='Z'
            if not kin.model.jnt_limited[model_joint.id]:
                assert not typed.GetLowerLimitAttr().HasAuthoredValueOpinion()
                assert not typed.GetUpperLimitAttr().HasAuthoredValueOpinion()
            # Joint axes transformed by each child frame retain the original
            # signed MuJoCo axis even for negative sliders and rotated links.
            q=joint.GetLocalRot1Attr().Get();quat=np.r_[q.GetReal(),q.GetImaginary()]
            matrix=np.empty(9);kin.mj.mju_quat2Mat(matrix,quat)
            np.testing.assert_allclose(matrix.reshape(3,3)[:,2],model_joint.axis,atol=2e-7)
        import xml.etree.ElementTree as ET
        for joint in ET.parse(directory/'aloha.urdf').getroot().findall('joint'):
            parent='/World/Robot/'+joint.find('parent').get('link')
            child='/World/Robot/'+joint.find('child').get('link')
            targets=UsdPhysics.FilteredPairsAPI(stage.GetPrimAtPath(parent)).GetFilteredPairsRel().GetTargets()
            assert child in [str(p) for p in targets]
        textures=[p.GetAttribute('inputs:file').Get() for p in stage.Traverse() if p.GetAttribute('info:id').Get()=='UsdUVTexture']
        authorized={str(directory/v['texture']) for v in manifest['robot_visuals'] if v['texture']}
        assert textures and {v.path for v in textures}==authorized
        fallbacks={v['mesh'] for v in manifest['robot_visuals'] if v['missing_source_uv']}
        assert len(fallbacks)==12
        for geom_id in range(kin.model.ngeom):
            if not (kin.model.geom_contype[geom_id] or kin.model.geom_conaffinity[geom_id]):continue
            body_id=int(kin.model.geom_bodyid[geom_id])
            path=f'{paths[body_id]}/geom_{geom_id}' if body_id else f'/World/Static/world_geom_{geom_id}'
            prim=stage.GetPrimAtPath(path)
            material,_=UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial(materialPurpose='physics')
            properties=UsdPhysics.MaterialAPI(material.GetPrim())
            body=kin.model.body(body_id).name;name=kin.model.geom(geom_id).name
            expected=[.5,.5,0] if body in {'block1','block2'} or name in {'table','wall'} else [.3,.3,.1]
            np.testing.assert_allclose([properties.GetStaticFrictionAttr().Get(),properties.GetDynamicFrictionAttr().Get(),properties.GetRestitutionAttr().Get()],expected,atol=2e-8)
            contact=PhysxSchema.PhysxCollisionAPI(prim)
            np.testing.assert_allclose(contact.GetContactOffsetAttr().Get(),.01,atol=1e-8)
            assert contact.GetRestOffsetAttr().Get()==0
        print(json.dumps({'links':54,'dofs':38,'texture_files':len(authorized),'fallback_meshes':12,'physics_steps':0}))
        kin.close()
    ''')
    result=subprocess.run([str(python),'-c',code,str(snapshot),str(schema)],env=environment,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
    assert '"physics_steps": 0' in result.stdout
