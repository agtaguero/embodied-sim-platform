"""Workbench execution for the optional released-order MimicGen source pool."""
from __future__ import annotations

import copy
import hashlib
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from local_platform.native.content import canonical
from ..native import CandidateStop, generation_loop
from ..robocasa_mimicgen_tasks_runtime import verify_bound_execution
from ..robocasa_shared.mimicgen_recording import TaskRecordingEnv
from ..source_replay import file_hash
from .binding import execution_binding, recipe_binding, released_pool
from .source import verify_annotations, write_source
from ..robocasa_shared.mimicgen import (CAMERAS, RecordingEnv, RecordingInterface,
    _official_api, _config, _terminal, _arrays, _profile)


def generate(spec, output_dir, emit):
    verify_bound_execution(spec, recipe_binding, execution_binding)
    from mimicgen.scripts.prepare_src_dataset import prepare_src_dataset

    execution = spec['execution']
    runtime = execution['mimicgen_runtime']
    selection = execution['mimicgen_input']['selection']
    with TemporaryDirectory(prefix='mimicgen-source-', dir=output_dir) as staging:
        raw = Path(staging) / 'source.hdf5'
        prepared = Path(staging) / 'prepared.hdf5'
        write_source(execution, raw)
        # Catch any released payload changed between the preflight and conversion.
        pool = released_pool(Path(execution['runtime_root']), spec['recipe']['task_id'],
                             execution['official_source']['source'], fresh=True)
        if pool['mimicgen_input'] != execution['mimicgen_input'] or pool['official_source'] != execution['official_source']:
            raise ValueError('Expanded source pool changed during conversion')
        prepare_src_dataset(str(raw), runtime['interface_name'], 'robosuite', None, selection['n'], str(prepared))
        verify_annotations(raw, prepared, execution['mimicgen_input']['selected_episodes'], runtime['interface_name'])
        prepared_record = dict(path=str(prepared), sha256=file_hash(prepared),
                               interface_name=runtime['interface_name'], interface_type='robosuite',
                               demo_keys=[r['hdf5_demo'] for r in execution['mimicgen_input']['selected_episodes']])
        bound = dict(execution, mimicgen_prepared=prepared_record)
        return generate_prepared(dict(spec, execution=bound), output_dir, emit, file_hash(raw))


def generate_prepared(spec, output_dir, emit, raw_sha256):
    execution, request, recipe = spec['execution'], spec['request'], spec['recipe']
    prepared, runtime = execution['mimicgen_prepared'], execution['mimicgen_runtime']
    api = _official_api()
    selected = api.demo_keys(prepared['path'], filter_key=None, n=execution['mimicgen_input']['selection']['n'])
    if list(selected) != prepared['demo_keys']:
        raise ValueError('Official prepared demo selection differs from the frozen plan')
    source_metadata = api.env_metadata(dataset_path=prepared['path'])
    diagnostics = {}

    def candidate(index, seed, deadline, remaining_bytes):
        env, recorder = None, None
        detail = diagnostics[index] = dict(environment_seed=seed, attempted_candidates=1)
        try:
            config = _config(api, execution, seed)
            with config.values_unlocked():
                config.experiment.source.n = len(selected)
            metadata = copy.deepcopy(source_metadata)
            metadata['env_kwargs'].update(dict(config.experiment.task.kwargs))
            if time.monotonic() >= deadline:
                raise CandidateStop('wall_time_budget')
            env = api.create_env(env_meta=metadata, env_name=config.experiment.task.name,
                robot=config.experiment.task.robot, gripper=config.experiment.task.gripper,
                camera_names=list(CAMERAS), camera_height=128, camera_width=128, seed=seed)
            budgets = dict(max_steps=request['max_steps'], max_bytes=remaining_bytes, deadline=deadline)
            if runtime['expected_gripper'] is None:
                recorder = RecordingEnv(env, **budgets)
            else:
                recorder = TaskRecordingEnv(env, expected_gripper=runtime['expected_gripper'], diagnostics=detail, **budgets)
            interface = api.make_interface(prepared['interface_name'], prepared['interface_type'], env=env.base_env)
            generator = api.generator(task_spec=api.task_spec.from_json(config.task.task_spec.dump()),
                dataset_path=prepared['path'], demo_keys=list(selected))
            valid = list(generator.demo_keys)
            if len(valid) < 5 or valid != [key for key in selected if key in valid]:
                raise ValueError('Official generator returned invalid filtered source keys')
            detail.update(valid_source_demo_keys=valid, excluded_source_demo_keys=sorted(set(selected) - set(valid)))
            result = generator.generate(env=recorder, env_interface=RecordingInterface(interface, recorder),
                select_src_per_subtask=config.experiment.generation.select_src_per_subtask,
                transform_first_robot_pose=config.experiment.generation.transform_first_robot_pose,
                interpolate_from_last_target_pose=config.experiment.generation.interpolate_from_last_target_pose,
                render=False, video_writer=None, pause_subtask=False)
            recorder.check()
            terminal, final_obs, before_success, final_success = _terminal(env)
            arrays = _arrays(result, recorder, terminal, final_obs, final_success)
            if bool(result['success']) != any(recorder.successes):
                raise ValueError('Official any-step success differs from observed native predicates')
            raw_indices = np.asarray(result['src_demo_inds'])
            if raw_indices.ndim != 1 or raw_indices.dtype.kind not in 'iu':
                raise ValueError('Invalid official stage indices')
            indices = raw_indices.tolist()
            if not indices or any(index < 0 or index >= len(valid) for index in indices):
                raise ValueError('Official source indices are outside the filtered demo pool')
            labels = np.asarray(result['src_demo_labels'])
            if labels.shape != (len(recorder.actions), 1) or labels.dtype.kind not in 'iu' or not set(labels.ravel()) <= set(indices):
                raise ValueError('Official per-action source labels differ from selected sources')
            keys = [valid[index] for index in indices]
            initial = result['initial_state']
            ep_meta = json.loads(initial['ep_meta'])
            scene = dict(model_xml=initial['model'], episode_metadata=ep_meta,
                model_xml_sha256=hashlib.sha256(initial['model'].encode()).hexdigest(),
                episode_metadata_sha256=hashlib.sha256(initial['ep_meta'].encode()).hexdigest(),
                initial_state_sha256=hashlib.sha256(np.asarray(initial['states']).tobytes()).hexdigest())
            quality = dict(native_success=bool(result['success']), official_any_step_success=bool(result['success']),
                native_success_definition='Unmodified official MimicGen OR of native task predicates after control calls',
                final_native_success=final_success, final_native_success_before_forward=before_success,
                steps=len(recorder.actions), complete_episode=True, finite=True, reward_available=True,
                initial_state_success=recorder.pre_successes[0],
                first_success_step=next((i + 1 for i, value in enumerate(recorder.successes) if value), None))
            detail.update(steps=len(recorder.actions), reward_count=len(recorder.rewards), reward_sum=float(sum(recorder.rewards)),
                official_any_step_success=bool(result['success']), final_native_success=final_success,
                source_demo_keys=keys, source_demo_inds=indices, complete_episode=True,
                scene_model_xml_sha256=scene['model_xml_sha256'], initial_state_sha256=scene['initial_state_sha256'])
            source = execution['mimicgen_input']
            provenance = dict(provider=recipe['provider'], task_id=recipe['task_id'], generation_method='DEMO_AUGMENT',
                source_id=execution['official_source']['source']['id'], source_sha256=execution['official_source']['source']['sha256'],
                input_sha256=raw_sha256, source_pool_sha256=source['source_pool_sha256'], prepared_sha256=prepared['sha256'], template_sha256=runtime['template']['sha256'],
                source_demo_keys=keys, source_demo_inds=indices, source_demo_labels=labels.ravel().tolist(),
                valid_source_demo_keys=valid, excluded_source_demo_keys=detail['excluded_source_demo_keys'],
                source_selection=source['selection'], new_scene=True, scene=scene,
                environment_seed=seed, official_calls_per_candidate=1, official_any_step_success=bool(result['success']),
                final_native_success=final_success, final_native_success_before_forward=before_success,
                native_success_after_calls=recorder.successes, native_done_after_calls=recorder.dones,
                official_pretrain_compat=runtime['pretrain_compat'], task_kwargs=dict(config.experiment.task.kwargs),
                resolved_config_sha256=hashlib.sha256(canonical(json.loads(config.dump()))).hexdigest(),
                official_source_revisions={name: item['revision'] for name, item in runtime['sources'].items()},
                reset_count=recorder.resets, state_forcing_after_initialization=False,
                generated_commands_bitwise_verified=True, generated_states_bitwise_verified=True,
                terminal_state_controls_bitwise_unchanged=True, terminal_extra_physics_steps=0,
                algorithm_modified=False, controller_modified=False, official_benchmark_score=False,
                trajectory_memory_guard='3x retained ndarray/string payload plus terminal frame reserve; excludes fixed runtime/engine memory')
            if isinstance(recorder, TaskRecordingEnv):
                provenance['resolved_gripper_binding'] = recorder.gripper_binding
            if env.base_env.control_freq != 20 or env.base_env.sim.model.opt.timestep != .002:
                raise ValueError('Official environment control/physics frequency differs')
            recorder.check()
            return arrays, _profile(recipe, metadata['env_kwargs']['controller_configs']), quality, provenance
        finally:
            if recorder is not None:
                detail.setdefault('steps', len(recorder.actions))
                detail.setdefault('reward_count', len(recorder.rewards))
                detail.setdefault('complete_episode', False)
            if env is not None:
                env.base_env.close()

    def report_event(kind, **fields):
        if kind == 'candidate':
            fields.update(diagnostics.get(fields['index'], {}))
        emit(kind, **fields)

    result = generation_loop(spec, output_dir, report_event, candidate)
    for report in result['candidates']:
        report.update(diagnostics.get(report['index'], {}))
    return result
