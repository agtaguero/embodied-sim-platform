"""Native Aloha geometry/drive semantics in explicitly identified MuJoCo physics."""
from pathlib import Path
import os
import xml.etree.ElementTree as ET
import numpy as np
from .assets import read_manifest

DT = .0005
SUBSTEPS = 8


def text(values):
    return ' '.join(format(float(v), '.17g') for v in values)


def quaternion(rpy):
    r,p,y=np.asarray(rpy)/2
    cr,cp,cy,sr,sp,sy=np.cos(r),np.cos(p),np.cos(y),np.sin(r),np.sin(p),np.sin(y)
    return [cr*cp*cy+sr*sp*sy,sr*cp*cy-cr*sp*sy,cr*sp*cy+sr*cp*sy,cr*cp*sy-sr*sp*cy]


def model_xml(directory, base_pose, object_poses, expected_sha256=None):
    import mujoco
    directory = Path(directory)
    manifest, physics, sha = read_manifest(directory, expected_sha256)
    physics['material_fallbacks'] = sorted({entry['mesh'] for entry in manifest['robot_visuals'] if entry['missing_source_uv']})
    urdf=ET.parse(directory/'aloha.urdf').getroot()
    extension=ET.SubElement(urdf,'mujoco')
    ET.SubElement(extension,'compiler',meshdir=str(directory),discardvisual='false',fusestatic='false',strippath='false')
    spec=mujoco.MjSpec.from_string(ET.tostring(urdf,encoding='unicode'))
    for mesh in spec.meshes:
        if mesh.name.startswith('visual_'):
            # Surface-only decorative parts have no physical mass contribution.
            mesh.inertia=mujoco.mjtMeshInertia.mjMESH_INERTIA_SHELL
    spec.compile()
    root=ET.fromstring(spec.to_xml())
    root.set('model','robotwin_aloha_stack_original_asset_port_v1')
    root.find('compiler').set('texturedir',str(directory))
    defaults=ET.SubElement(root,'default')
    ET.SubElement(defaults,'geom',solref='.001 1',solimp='.9999 .9999 .001')
    ET.SubElement(root,'option',timestep=str(DT),integrator='implicitfast',gravity='0 0 -9.81',iterations='100',cone='elliptic',impratio='10')
    assets,world=root.find('asset'),root.find('worldbody')
    base=world.find('body');base.set('pos',text(base_pose[:3]));base.set('quat',text(base_pose[3:]))
    bodies={body.get('name'):body for body in base.iter('body')}
    for link in physics['links']:
        body=bodies[link['name']]
        for old in list(body.findall('inertial')):body.remove(old)
        ET.SubElement(body,'inertial',mass=str(link['mass']),pos=text(link['cmass_pose_wxyz'][:3]),
                      quat=text(link['cmass_pose_wxyz'][3:]),diaginertia=text(link['principal_inertia']))
    # Preserve source coordinates at full precision after MuJoCo XML serialization.
    for joint in urdf.findall('joint'):
        origin=joint.find('origin');body=bodies[joint.find('child').get('link')]
        if origin is not None:
            body.set('pos',origin.get('xyz','0 0 0'))
            body.set('quat',text(quaternion(np.fromstring(origin.get('rpy','0 0 0'),sep=' '))))
    for joint in base.iter('joint'):
        joint.set('damping','0')
        # Native set_drive_property omits force_limit (infinite), overriding URDF effort.
        joint.attrib.pop('actuatorfrcrange', None)
        joint.attrib.pop('actuatorfrclimited', None)
    for i,geom in enumerate(base.iter('geom')):
        geom.set('name',f'robot_geom_{i}')
        if geom.get('contype','1')!='0':
            geom.set('rgba','0 0 0 0')
            geom.set('friction','.3 .005 .0001')
    # PhysX articulations disable contacts between adjacent links. MuJoCo's
    # parent filter treats welded-to-world parents differently, so bind each
    # native parent/child pair explicitly. The planner SRDF is not applied.
    contact=ET.SubElement(root,'contact')
    for joint in urdf.findall('joint'):
        ET.SubElement(contact,'exclude',body1=joint.find('parent').get('link'),body2=joint.find('child').get('link'))
    used=set()
    for entry in manifest['robot_visuals']:
        name=Path(entry['mesh']).stem
        if name in used:continue
        used.add(name);attrs={'name':name,'rgba':text(entry['rgba'])}
        if entry['texture']:
            ET.SubElement(assets,'texture',name=name,type='2d',file=entry['texture']);attrs['texture']=name
        ET.SubElement(assets,'material',**attrs)
        for geom in base.iter('geom'):
            if geom.get('mesh')==name:
                geom.set('material',name);geom.attrib.pop('rgba',None)
    ET.SubElement(world,'geom',name='ground',type='plane',size='50 50 .1',rgba='.4 .4 .4 1',
                  friction=text([physics['ground']['material'][1], .005, .0001]))
    ET.SubElement(world,'geom',name='wall',type='box',size='3 .6 1.5',pos='0 1 1.5',rgba='1 .9 .9 1',friction='.5 .005 .0001')
    ET.SubElement(world,'geom',name='table',type='box',size='.6 .35 .025',pos='0 0 .715',rgba='1 1 1 1',friction='.5 .005 .0001')
    for i in (-1,1):
        for j in (-1,1):
            ET.SubElement(world,'geom',name=f'leg_{i}_{j}',type='box',size='.025 .025 .368',pos=text([i*.55,j*.3,.368]),rgba='1 1 1 1',friction='.3 .005 .0001')
    for i,pose in enumerate(object_poses):
        body=ET.SubElement(world,'body',name=f'block{i+1}',pos=text(pose[:3]),quat=text(pose[3:]))
        ET.SubElement(body,'freejoint',name=f'block{i+1}_joint')
        ET.SubElement(body,'geom',name=f'block{i+1}_geom',type='box',size='.025 .025 .025',mass='.125',
                      rgba='1 0 0 1' if i==0 else '0 1 0 1',friction='.5 .005 .0001')
    actuator=ET.SubElement(root,'actuator')
    for name in physics['active_joint_order']:
        ET.SubElement(actuator,'position',name=name,joint=name,kp='1000',kv='200')
    eye=np.array([-.032,-.45,1.35]);forward=np.array([0,.6,-.8]);forward/=np.linalg.norm(forward)
    x=np.array([1.,0,0]);y=np.cross(-forward,x)
    ET.SubElement(world,'camera',name='head_camera',pos=text(eye),xyaxes=text(np.r_[x,y]),fovy='37')
    ET.SubElement(world,'light',pos='0 0 3',dir='0 0 -1',diffuse='.8 .8 .8')
    return ET.tostring(root,encoding='unicode'),physics,sha


class MujocoEngine:
    def __init__(self,directory,metadata,arrays,expected_sha256=None,*,rgb=True):
        import mujoco
        self.mj=mujoco
        base=arrays['state__robot_base_pose_wxyz'][0,0]
        xml,physics,self.asset_sha=model_xml(directory,base,arrays['state__object_pose_world_wxyz'][0],expected_sha256)
        self.model=mujoco.MjModel.from_xml_string(xml);self.data=mujoco.MjData(self.model)
        self.order=physics['active_joint_order']
        source_order=[s.split(':',1)[1] for s in metadata['profile']['joint_order']]
        if source_order!=self.order:raise ValueError('Original native joint order changed')
        self.q_indices=np.array([self.model.jnt_qposadr[self.model.joint(name).id] for name in self.order])
        self.v_indices=np.array([self.model.jnt_dofadr[self.model.joint(name).id] for name in self.order])
        self.data.qpos[self.q_indices]=arrays['obs__joint_position'][0]
        self.data.qvel[self.v_indices]=arrays['obs__joint_velocity'][0]
        self.blocks=[self.model.body(f'block{i}').id for i in (1,2)]
        for i in range(2):
            j=self.model.joint(f'block{i+1}_joint').id;v=self.model.jnt_dofadr[j];q=self.model.jnt_qposadr[j]
            velocity=arrays['state__object_velocity_world'][0,i]
            self.data.qvel[v:v+3]=velocity[:3]
            inverse=self.data.qpos[q+3:q+7].copy();inverse[1:]*=-1
            self.mj.mju_rotVecQuat(self.data.qvel[v+3:v+6],velocity[3:].astype(float),inverse)
        self.mj.mj_forward(self.model,self.data)
        self.steps=0
        self.base_pose=np.asarray(base).copy()
        self.tcp_frames=metadata['profile']['tcp_frame']
        self.provenance={'physics_engine':'MuJoCo '+mujoco.__version__,
                         'native_port_asset_sha256':self.asset_sha,
                         'physics_timestep_seconds':DT,'physics_substeps_per_source_drive':SUBSTEPS,
                         'drive_stiffness':1000,'drive_damping':200,'drive_force_limit':'native FLT_MAX (unbounded in MuJoCo)',
                         'initial_state_restorations':1,'state_overwrites_after_initialization':0,
                         'force_compensation':'target-engine measured qfrc_bias recomputed at every physics substep',
                         'collision_filter':'adjacent URDF link pairs excluded; planner SRDF not applied',
                         'solver':'implicitfast; elliptic friction cone; 100 iterations; soft contact differs from PhysX',
                         'contact_limitations':'MuJoCo has different restitution/contact-offset semantics; original scalar sliding friction preserved',
                         'render_limitations':'original visual geometry/UV retained; source meshes lacking UV use baseColor only (not pixel-equivalent)',
                         'material_fallback_meshes':physics['material_fallbacks'],
                         'task_expert_executed':False,'official_benchmark_score':False}
        self.renderer=mujoco.Renderer(self.model,height=240,width=320) if rgb else None
        if self.renderer is not None:
            from OpenGL import GL
            renderer=GL.glGetString(GL.GL_RENDERER)
            if renderer is None:
                raise RuntimeError('Renderer did not expose its actual device')
            self.provenance['actual_gl_renderer']=renderer.decode()
            if os.environ.get('LIBGL_ALWAYS_SOFTWARE')=='1' and b'llvmpipe' not in renderer.lower():
                raise RuntimeError('Requested CPU rendering unexpectedly selected another device')

    def step(self,positions,velocities):
        positions,velocities=np.asarray(positions),np.asarray(velocities)
        if positions.shape!=(38,) or velocities.shape!=(38,) or not np.isfinite(positions).all() or not np.isfinite(velocities).all():
            raise ValueError('Expected all original 38 joint drive requests')
        self.data.ctrl[:]=positions
        # Implicit actuator damping, requested drive velocity, native passive-force compensation.
        forces=[]
        for _ in range(SUBSTEPS):
            self.data.qfrc_applied[:]=0
            self.mj.mj_forward(self.model,self.data)
            actual_force=self.data.qfrc_bias[self.v_indices].copy()
            self.data.qfrc_applied[self.v_indices]=actual_force+200*velocities
            self.mj.mj_step(self.model,self.data);self.steps+=1
            forces.append(actual_force)
        self.mj.mj_forward(self.model,self.data)
        if abs(self.data.time-self.steps*DT)>1e-8:raise RuntimeError('Unexpected MuJoCo stepping')
        return np.asarray(forces)

    def state(self):
        poses=np.stack([np.r_[self.data.xpos[b],self.data.xquat[b]] for b in self.blocks])
        velocities=[]
        for b in self.blocks:
            value=np.zeros(6);self.mj.mj_objectVelocity(self.model,self.data,self.mj.mjtObj.mjOBJ_BODY,b,value,0)
            velocities.append(np.r_[value[3:],value[:3]])
        tcp=[]
        for side in ('left','right'):
            value=self.tcp_frames[side];body=self.model.body(value['link_name']).id
            local=np.asarray(value['link_to_tcp_matrix']);rotation=self.data.xmat[body].reshape(3,3)
            quat=np.empty(4);self.mj.mju_mat2Quat(quat,(rotation@local[:3,:3]).reshape(-1))
            tcp.append(np.r_[self.data.xpos[body]+rotation@local[:3,3],quat])
        return {'obs__joint_position':self.data.qpos[self.q_indices].copy(),
                'obs__joint_velocity':self.data.qvel[self.v_indices].copy(),
                'state__object_pose_world_wxyz':poses,'state__object_velocity_world':np.asarray(velocities),
                'state__robot_base_pose_wxyz':self.base_pose[None].copy(),
                'state__tcp_pose_world_wxyz':np.asarray(tcp)}

    def frame(self):
        result=self.state()
        if self.renderer is not None:
            before=self.data.time;self.renderer.update_scene(self.data,camera='head_camera')
            result['obs__rgb_head_camera']=self.renderer.render().copy()
            if before!=self.data.time:raise RuntimeError('RGB advanced physics')
        return result

    def success(self,gripper_fraction):
        poses=self.state()['state__object_pose_world_wxyz']
        return bool(np.all(abs(poses[1,:3]-poses[0,:3]-[0,0,.05])<[.025,.025,.012]) and np.all(np.asarray(gripper_fraction)>.8))

    def close(self):
        if self.renderer is not None:self.renderer.close()
