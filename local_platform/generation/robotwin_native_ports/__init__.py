"""Original Aloha task assets with finite native-drive replay in another engine."""
from __future__ import annotations

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, generation_loop
from ..native_augmentation import lineage
from .source import FIELDS, JOINTS, load_source


def profile(backend, source_profile):
    order = ['entity0:' + name for name in JOINTS]
    fields = {key: dict(source_profile['command_fields'][key]) for key in ('joint_drive_position','joint_drive_velocity')}
    fields.update({
        'source_feedforward_force': {'chunk_shape':[15,38], 'meaning':'unmodified original SAPIEN passive force; retained evidence, not applied'},
        'target_passive_force': {'chunk_shape':[15,8,38], 'meaning':'target-engine gravity/Coriolis compensation applied at every 2000 Hz physical substep'},
        'valid_substeps': {'chunk_shape':[15], 'meaning':'true source-drive rows executed; padding never executed'},
        'gripper_normalized': {'chunk_shape':[15,2], 'meaning':'original requested cached open fraction, native predicate input'},
    })
    return {'benchmark_id':'robotwin','task_id':'stack_blocks_two','backend_id':backend,
            'robot_id':'aloha-agilex','control_mode':'native_dense_joint_position_velocity',
            'task_variant':'native_asset_dataset_replay.v1','official_benchmark_score':False,
            'joint_order':order,'command_fields':fields,'source_drive_frequency_hz':250,
            'physics_frequency_hz':2000,'physics_substeps_per_source_drive':8,
            'control_frequency_hz':250/15,'timing_mode':'dense_source_drives_with_8_target_physics_substeps',
            'timing':'state t, up to 15 original drive requests with 8 actual physics substeps each, state t+1',
            'quaternion_order':'wxyz','coordinate_frame':'source world Z-up, metres',
            'semantic_actors':{'block1':0,'block2':1},'tcp_frame':source_profile['tcp_frame'],
            'rgb':{'head_camera':[240,320,3], 'meaning':'actual engine RGB; original D435 head extrinsics and fovy'},
            'reward_available':False,'reward_definition':'zero placeholder; original task has no reward',
            'end_condition':'all finite source commands executed; final measured native task predicate passes',
            'success':'abs(block2.xyz-block1.xyz-[0,0,.05]) < [.025,.025,.012] and both requested gripper fractions > .8',
            'limitations':'Cross-engine task port, not original cuRobo expert or official benchmark score. Contact solver/rendering differ; source meshes lacking UV use baseColor only; exact list in provenance.'}


def generate(spec, output_dir, emit):
    from .mujoco_engine import MujocoEngine
    return generate_with_engine(spec, output_dir, emit, MujocoEngine)


def generate_with_engine(spec, output_dir, emit, engine_factory):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    if (recipe.get('backend_id') != 'mujoco' or recipe.get('task_id') != 'stack_blocks_two'
            or recipe.get('method') != 'SOURCE_REPLAY' or recipe.get('source_kind') != 'dataset'
            or recipe.get('robot_id') != 'aloha-agilex'
            or recipe.get('control_mode') != 'native_dense_joint_position_velocity'):
        raise ValueError('Original Aloha dataset-replay binding is not implemented')

    def candidate(index, seed, deadline, remaining_bytes):
        metadata, source = load_source(spec, index)
        engine = None
        buffer = EpisodeBuffer(request['max_steps'], remaining_bytes, deadline)
        try:
            engine = engine_factory(execution['native_port_asset_root'], metadata, source,
                                    execution['native_port_asset_sha256'], rgb=True)
            first = engine.frame()
            if engine.success(source['command__gripper_normalized'][0,0]):
                raise CandidateStop('already_successful_initial_state')
            errors = {key:float(np.max(abs(first[key]-source[key][0]))) for key in (
                'obs__joint_position','obs__joint_velocity','state__object_pose_world_wxyz','state__object_velocity_world')}
            if max(errors.values()) > 2e-6:
                raise CandidateStop('initial_physical_state_restoration_differs')
            buffer.reset(first)
            for window, mask in enumerate(source['command__valid_substeps']):
                buffer.check()
                target_forces = np.zeros((15,8,38), dtype=np.float64)
                for step in np.flatnonzero(mask):
                    buffer.check()
                    target_forces[step] = engine.step(source['command__joint_drive_position'][window,step],
                                                      source['command__joint_drive_velocity'][window,step])
                command = {'command__'+key:source['command__'+key][window].copy()
                           for key in ('joint_drive_position','joint_drive_velocity','valid_substeps','gripper_normalized')}
                command.update(command__source_feedforward_force=source['command__feedforward_force'][window].copy(),
                               command__target_passive_force=target_forces)
                buffer.append(command, engine.frame(), 0., False, False, round(engine.steps*.0005*1e9))
            final_grip = source['command__gripper_normalized'][source['command__valid_substeps']][-1]
            if not engine.success(final_grip):
                raise CandidateStop('ported_native_task_predicate_failed')
            arrays = buffer.finish()
            rgb = arrays['obs__rgb_head_camera']
            if rgb.shape != (buffer.steps+1,240,320,3) or rgb.dtype != np.uint8 or rgb.std() <= 1:
                raise CandidateStop('native_port_rgb_invalid')
            quality = {'native_success':True,'complete_episode':True,'finite':True,'steps':buffer.steps,
                       'physics_steps':engine.steps,'source_drive_steps':int(source['command__valid_substeps'].sum()),
                       'initial_state_success':False,'reward_available':False,'rgb_valid':True,'rgb_frames':len(rgb),
                       'official_benchmark_score':False}
            provenance = {**engine.provenance, **lineage(spec,metadata), 'provider':recipe['provider'],
                          'backend_id':recipe['backend_id'],'source_kind':'dataset',
                          'source_initial_state_errors':errors,'source_selection':'finite seed-offset sequence without repetition',
                          'scene_expansion':False,'native_source_revision':metadata['provenance']['source']['revision']}
            return arrays, profile(recipe['backend_id'],metadata['profile']), quality, provenance
        finally:
            if engine is not None:
                engine.close()
    return generation_loop(spec, output_dir, emit, candidate)
