"""Original Aloha assets and finite native drives executed by Isaac PhysX.

The MuJoCo binding supplies asset parsing and FK only. Its dynamics are never
stepped here, and the original SAPIEN feedforward forces remain source evidence.
"""
from __future__ import annotations

import numpy as np

from .native import CandidateStop, EpisodeBuffer, generation_loop
from .native_augmentation import lineage
from .portable.isaac import IsaacSession, IsaacEngine as RenderLifecycle
from .robotwin_native_ports import profile as source_profile
from .robotwin_native_ports.mujoco_engine import MujocoEngine as Kinematics
from .robotwin_native_ports.source import load_source

DT = .004
SUBSTEPS = 1


def initial_state_errors(actual, source):
    """Compare physical poses without changing their recorded quaternion signs."""
    errors = {}
    for key in ('obs__joint_position', 'obs__joint_velocity', 'state__object_pose_world_wxyz',
                'state__object_velocity_world', 'state__robot_base_pose_wxyz'):
        first, expected = actual[key], source[key][0]
        if key.endswith('_wxyz'):
            position = float(np.max(abs(first[..., :3]-expected[..., :3])))
            quaternion = np.minimum(np.max(abs(first[..., 3:]-expected[..., 3:]), axis=-1),
                                    np.max(abs(first[..., 3:]+expected[..., 3:]), axis=-1))
            errors[key] = max(position, float(np.max(quaternion)))
        else:
            errors[key] = float(np.max(abs(first-expected)))
    return errors


class IsaacEngine(RenderLifecycle):
    def __init__(self, directory, metadata, arrays, expected_sha256=None, *, session, rgb=True):
        import omni.timeline
        import omni.usd
        from isaacsim.core.experimental.prims import Articulation, RigidPrim
        from .robotwin_port_isaac_assets import author

        self.session, self.manager = session, session.manager
        self.timeline = omni.timeline.get_timeline_interface()
        self.timeline.stop()
        omni.usd.get_context().new_stage()
        session.app.update()
        self.stage = omni.usd.get_context().get_stage()
        if self.manager.get_active_physics_engine() != 'physx':
            if not self.manager.switch_physics_engine('physx'):
                raise RuntimeError('Unable to activate Aloha port PhysX backend')
        if self.manager.get_active_physics_engine() != 'physx':
            raise RuntimeError('Aloha port did not select PhysX')
        self.manager.enable_fabric(rgb)
        self.kin = Kinematics(directory, metadata, arrays, expected_sha256, rgb=False)
        paths = author(self.stage, self.kin, directory)
        self.arm = Articulation('/World/Robot')
        self.blocks = RigidPrim(['/World/Block1', '/World/Block2'], resolve_paths=False)
        self.links = RigidPrim([path for body, path in paths.items()
                               if body not in self.kin.blocks], resolve_paths=False)
        self.link_ids = [self.kin.model.body(path.rsplit('/', 1)[-1]).id for path in self.links.paths]
        self.max_link_position_error = 0.
        self.max_link_rotation_error = 0.
        self.product = self.annotator = None
        session.app.update()
        self.timeline.play()
        session.app.update()
        if set(self.arm.dof_names) != set(self.kin.order) or len(self.arm.dof_names) != 38:
            raise RuntimeError('PhysX articulation does not retain the original 38 joints')
        if not self.arm._physics_articulation_view.shared_metatype.fixed_base:
            raise RuntimeError('Original Aloha requires a fixed world root')
        self.indices = [self.arm.dof_names.index(name) for name in self.kin.order]
        # Restore the source initial state once, after runtime initialization.
        # No settling steps or later recorded-state writes are allowed.
        self.arm.set_dof_positions(arrays['obs__joint_position'][0][None], dof_indices=self.indices)
        self.arm.set_dof_velocities(arrays['obs__joint_velocity'][0][None], dof_indices=self.indices)
        self.arm.set_dof_armatures([0.], dof_indices=self.indices)
        self.arm.set_dof_position_targets(arrays['obs__joint_position'][0][None], dof_indices=self.indices)
        self.arm.set_dof_velocity_targets(arrays['obs__joint_velocity'][0][None], dof_indices=self.indices)
        poses, velocities = arrays['state__object_pose_world_wxyz'][0], arrays['state__object_velocity_world'][0]
        self.blocks.set_world_poses(poses[:, :3], poses[:, 3:])
        self.blocks.set_velocities(velocities[:, :3], velocities[:, 3:])
        stiffness, damping = self.arm.get_dof_gains(dof_indices=self.indices)
        force_limit = self.arm.get_dof_max_efforts(dof_indices=self.indices).numpy()
        if not (np.allclose(stiffness.numpy(), 1000., rtol=1e-5)
                and np.allclose(damping.numpy(), 200., rtol=1e-5)
                and np.allclose(force_limit, np.finfo(np.float32).max, rtol=1e-6)):
            raise RuntimeError('PhysX source PD gains/force limits differ in radian/metre units')
        self.measured_gains = {'kp': stiffness.numpy().tolist(), 'kd': damping.numpy().tolist(),
                               'force_limit': force_limit.tolist()}
        self._check_physics_assets()
        self.origin = self.manager.get_simulation_time()
        self.origin_steps = self.manager.get_num_physics_steps()
        self.steps = 0
        if rgb:
            self._camera()

    def _check_physics_assets(self):
        names = self.arm.link_names
        bodies = [self.kin.model.body(name).id for name in names]
        mass = self.arm.get_link_masses().numpy()[0]
        com, principal = self.arm.get_link_coms()
        com, principal = com.numpy()[0], principal.numpy()[0]
        # PhysX tensors return column-major inertia about COM, expressed in the
        # rigid-body prim frame. Applying the COM principal rotation again would
        # rotate anisotropic inertias twice.
        inertias = self.arm.get_link_inertias().numpy()[0].reshape(-1, 3, 3).transpose(0, 2, 1)
        gravity = self.arm.get_link_enabled_gravities().numpy()[0]
        expected = self.kin.model
        source_body_tensors = []
        for body in bodies:
            source_rotation = np.empty(9)
            self.kin.mj.mju_quat2Mat(source_rotation, expected.body_iquat[body])
            source_rotation = source_rotation.reshape(3, 3)
            source_body_tensors.append(source_rotation @ np.diag(expected.body_inertia[body]) @ source_rotation.T)
        if (len(names) != 54 or not np.all(gravity)
                or not np.allclose(mass, expected.body_mass[bodies], atol=1e-8, rtol=2e-5)
                or not np.allclose(com, expected.body_ipos[bodies], atol=2e-6, rtol=1e-5)
                or not np.allclose(inertias, source_body_tensors, atol=1e-8, rtol=2e-5)):
            differences = {'links': len(names), 'gravity_enabled': bool(np.all(gravity)),
                           'mass_max_abs': float(np.max(abs(mass-expected.body_mass[bodies]))),
                           'com_max_abs': float(np.max(abs(com-expected.body_ipos[bodies]))),
                           'body_inertia_max_abs': float(np.max(abs(inertias-np.asarray(source_body_tensors))))}
            raise RuntimeError('PhysX measured links/masses/COM/inertias/gravity differ from frozen native assets: '+str(differences))
        self.measured_assets = {'link_order': names, 'mass_kg': mass.tolist(),
                                'com_position_m': com.tolist(), 'com_principal_wxyz': principal.tolist(),
                                'inertia_tensor_kg_m2': inertias.tolist(), 'gravity_enabled': gravity.tolist()}

    def _camera(self):
        import omni.replicator.core as rep
        from pxr import Gf, UsdGeom, UsdLux
        light = UsdLux.DomeLight.Define(self.stage, '/World/Light')
        light.CreateIntensityAttr(300.)
        camera = UsdGeom.Camera.Define(self.stage, '/World/Camera')
        camera.CreateFocalLengthAttr(float(9 / np.tan(np.deg2rad(18.5))))
        camera.CreateHorizontalApertureAttr(24.)
        camera.CreateVerticalApertureAttr(18.)
        camera.CreateClippingRangeAttr(Gf.Vec2f(.01, 100.))
        eye, forward = np.array([-.032, -.45, 1.35]), np.array([0., .6, -.8])
        matrix = Gf.Matrix4d().SetLookAt(Gf.Vec3d(*eye), Gf.Vec3d(*(eye+forward)), Gf.Vec3d(0, 0, 1)).GetInverse()
        camera.AddTransformOp().Set(matrix)
        self.rep = rep
        rep.orchestrator.set_capture_on_play(False)
        self.product = rep.create.render_product('/World/Camera', (320, 240))
        self.annotator = rep.AnnotatorRegistry.get_annotator('rgb', device='cpu')
        self.annotator.attach(self.product)
        self.captures = 0

    def state(self):
        q = self.arm.get_dof_positions().numpy()[0, self.indices].copy()
        dq = self.arm.get_dof_velocities().numpy()[0, self.indices].copy()
        self.kin.data.qpos[self.kin.q_indices] = q
        self.kin.mj.mj_forward(self.kin.model, self.kin.data)
        positions, quaternions = self.links.get_world_poses()
        positions, quaternions = positions.numpy(), quaternions.numpy()
        error = float(np.max(np.linalg.norm(positions-self.kin.data.xpos[self.link_ids], axis=1)))
        expected = self.kin.data.xquat[self.link_ids]
        rotation_error = float(np.max(np.minimum(np.linalg.norm(quaternions-expected, axis=1),
                                                np.linalg.norm(quaternions+expected, axis=1))))
        self.max_link_position_error = max(error, self.max_link_position_error)
        self.max_link_rotation_error = max(rotation_error, self.max_link_rotation_error)
        if error > .0005 or rotation_error > .0005:
            raise RuntimeError(f'PhysX measured link frames differ from original FK: {error} m, {rotation_error} quaternion')
        tcp = []
        for side in ('left', 'right'):
            frame = self.kin.tcp_frames[side]
            body = self.kin.model.body(frame['link_name']).id
            index = self.link_ids.index(body)
            rotation = np.empty(9)
            self.kin.mj.mju_quat2Mat(rotation, quaternions[index].astype(float))
            local = np.asarray(frame['link_to_tcp_matrix'])
            quaternion = np.empty(4)
            self.kin.mj.mju_mat2Quat(quaternion, (rotation.reshape(3, 3) @ local[:3, :3]).ravel())
            tcp.append(np.r_[positions[index]+rotation.reshape(3, 3)@local[:3, 3], quaternion])
        object_positions, object_quaternions = self.blocks.get_world_poses()
        linear, angular = self.blocks.get_velocities()
        root = self.link_ids.index(self.kin.model.body('footprint').id)
        return {'obs__joint_position': q, 'obs__joint_velocity': dq,
                'state__object_pose_world_wxyz': np.c_[object_positions.numpy(), object_quaternions.numpy()],
                'state__object_velocity_world': np.c_[linear.numpy(), angular.numpy()],
                'state__robot_base_pose_wxyz': np.r_[positions[root], quaternions[root]][None],
                'state__tcp_pose_world_wxyz': np.asarray(tcp)}

    def step(self, positions, velocities):
        positions, velocities = np.asarray(positions), np.asarray(velocities)
        if (positions.shape != (38,) or velocities.shape != (38,)
                or not np.isfinite(positions).all() or not np.isfinite(velocities).all()):
            raise ValueError('Expected all original 38 finite joint drive requests')
        self.arm.set_dof_position_targets(positions[None], dof_indices=self.indices)
        self.arm.set_dof_velocity_targets(velocities[None], dof_indices=self.indices)
        forces = []
        for _ in range(SUBSTEPS):
            gravity = self.arm.get_dof_gravity_compensation_forces().numpy()
            coriolis = self.arm.get_dof_coriolis_and_centrifugal_compensation_forces().numpy()
            if gravity.shape != (1, 38) or coriolis.shape != (1, 38):
                raise RuntimeError('Fixed-root compensation forces have an unexpected layout')
            compensation = (gravity+coriolis)[0, self.indices]
            if not np.isfinite(compensation).all():
                raise RuntimeError('PhysX passive-force compensation is nonfinite')
            self.arm.set_dof_efforts(compensation[None], dof_indices=self.indices)
            self.manager.step(steps=1, update_fabric=self.session.rgb)
            self.steps += 1
            forces.append(compensation.copy())
        if (self.manager.get_num_physics_steps()-self.origin_steps != self.steps
                or abs(self.manager.get_simulation_time()-self.origin-self.steps*DT) > 1e-5):
            raise RuntimeError('Isaac Aloha physics counter/time differs from explicit steps')
        return np.asarray(forces)

    def frame(self):
        result = self.state()
        image = self.image()
        if image is not None:
            result['obs__rgb_head_camera'] = image
        return result

    def success(self, gripper_fraction):
        poses = self.state()['state__object_pose_world_wxyz']
        return bool(np.all(abs(poses[1, :3]-poses[0, :3]-[0, 0, .05]) < [.025, .025, .012])
                    and np.all(np.asarray(gripper_fraction) > .8))

    @property
    def provenance(self):
        return {'physics_engine': 'Isaac Sim 6.2.0.0 / PhysX', 'backend_id': 'isaacsim',
                'active_physics_engine': self.manager.get_active_physics_engine(),
                'native_port_asset_sha256': self.kin.asset_sha,
                'physics_timestep_seconds': DT, 'physics_substeps_per_source_drive': SUBSTEPS,
                'physics_steps': self.steps, 'render_physics_steps': 0, 'initial_settle_physics_steps': 0,
                'initialization_physics_steps_observed': self.origin_steps,
                'initial_state_restorations': 1, 'state_overwrites_after_initialization': 0,
                'measured_physx_pd_gains': self.measured_gains, 'measured_physx_link_assets': self.measured_assets,
                'max_measured_link_vs_original_fk_position_error_m': self.max_link_position_error,
                'max_measured_link_vs_original_fk_quaternion_error': self.max_link_rotation_error,
                'force_compensation': 'target PhysX measured gravity + Coriolis/centrifugal compensation every physical step',
                'kinematics': 'MuJoCo asset parser/FK only; no MuJoCo dynamics stepping',
                'collision_filter': 'adjacent URDF links excluded; planner SRDF not applied',
                'camera': 'RTX Replicator 320x240, original D435 head extrinsics and 37 degree vertical FOV',
                'material_fallback_meshes': self.kin.provenance['material_fallback_meshes'],
                'limitations': 'Isaac PhysX articulation/contacts and RTX rendering differ from SAPIEN; missing source UV uses baseColor',
                'task_expert_executed': False, 'official_benchmark_score': False}


def profile(source):
    result = source_profile('isaacsim', source)
    result.update(physics_frequency_hz=250, physics_substeps_per_source_drive=SUBSTEPS,
                  timing_mode='dense_source_drives_with_1_target_physics_step',
                  timing='state t, up to 15 original drive requests with one actual 250 Hz physics step each, state t+1')
    result['command_fields']['target_passive_force'] = {
        'chunk_shape': [15, SUBSTEPS, 38],
        'meaning': 'target PhysX gravity/Coriolis compensation applied at every 250 Hz physical step'}
    return result


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    if (recipe.get('backend_id') != 'isaacsim' or recipe.get('task_id') != 'stack_blocks_two'
            or recipe.get('method') != 'SOURCE_REPLAY' or recipe.get('source_kind') != 'dataset'
            or recipe.get('robot_id') != 'aloha-agilex'
            or recipe.get('control_mode') != 'native_dense_joint_position_velocity'):
        raise ValueError('Original Aloha Isaac dataset-replay binding is not implemented')
    session = None

    def candidate(index, seed, deadline, remaining_bytes):
        nonlocal session
        metadata, source = load_source(spec, index)
        engine = None
        buffer = EpisodeBuffer(request['max_steps'], remaining_bytes, deadline)
        try:
            if session is None:
                session = IsaacSession(rgb=True, width=320, height=240)
            engine = IsaacEngine(execution['native_port_asset_root'], metadata, source,
                                 execution['native_port_asset_sha256'], session=session, rgb=True)
            first = engine.frame()
            if engine.success(source['command__gripper_normalized'][0, 0]):
                raise CandidateStop('already_successful_initial_state')
            errors = initial_state_errors(first, source)
            if max(errors.values()) > 2e-6:
                raise CandidateStop('initial_physical_state_restoration_differs')
            buffer.reset(first)
            for window, mask in enumerate(source['command__valid_substeps']):
                buffer.check()
                forces = np.zeros((15, SUBSTEPS, 38), dtype=np.float64)
                for step in np.flatnonzero(mask):
                    buffer.check()
                    forces[step] = engine.step(source['command__joint_drive_position'][window, step],
                                               source['command__joint_drive_velocity'][window, step])
                command = {'command__'+key: source['command__'+key][window].copy() for key in
                           ('joint_drive_position', 'joint_drive_velocity', 'valid_substeps', 'gripper_normalized')}
                command.update(command__source_feedforward_force=source['command__feedforward_force'][window].copy(),
                               command__target_passive_force=forces)
                buffer.append(command, engine.frame(), 0., False, False, round(engine.steps*DT*1e9))
            final_grip = source['command__gripper_normalized'][source['command__valid_substeps']][-1]
            if not engine.success(final_grip):
                raise CandidateStop('ported_native_task_predicate_failed')
            arrays = buffer.finish()
            rgb = arrays['obs__rgb_head_camera']
            if rgb.shape != (buffer.steps+1, 240, 320, 3) or rgb.dtype != np.uint8 or rgb.std() <= 1:
                raise CandidateStop('native_port_rgb_invalid')
            quality = {'native_success': True, 'complete_episode': True, 'finite': True, 'steps': buffer.steps,
                       'physics_steps': engine.steps, 'source_drive_steps': int(source['command__valid_substeps'].sum()),
                       'initial_state_success': False, 'reward_available': False, 'rgb_valid': True,
                       'rgb_frames': len(rgb), 'official_benchmark_score': False}
            provenance = {**engine.provenance, **lineage(spec, metadata), 'provider': recipe['provider'],
                          'backend_id': 'isaacsim', 'source_kind': 'dataset', 'source_initial_state_errors': errors,
                          'source_selection': 'finite seed-offset sequence without repetition',
                          'scene_expansion': False, 'native_source_revision': metadata['provenance']['source']['revision']}
            return arrays, profile(metadata['profile']), quality, provenance
        finally:
            if engine is not None:
                engine.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate)
    finally:
        if session is not None:
            import atexit
            atexit.register(session.close)
