"""Exact dynamic-door generation with passive official stage observations.

The bounded candidate flow follows tasks.py. Official generation, selection,
postprocessing, controls and predicates stay unchanged; only original calls and
returned source ranges are observed for dynamic lineage validation.
"""
from __future__ import annotations

import copy
import hashlib
import json
import time

import numpy as np

from local_platform.native.content import canonical
from ..native import CandidateStop, generation_loop
from .object_scratch import native_object_scratch
from .mimicgen import (CAMERAS, RecordingInterface,
    _official_api, _config, _terminal, _arrays, _profile)
from .mimicgen_recording import TaskRecordingEnv


class DynamicStageInterface(RecordingInterface):
    """Observe each original skip call and the actions between calls."""
    def __init__(self, interface, recorder):
        super().__init__(interface, recorder)
        self.stage_trace = []

    def skip_stage(self, stage_index):
        if type(stage_index) is not int or stage_index != len(self.stage_trace) or stage_index >= 4:
            raise ValueError('Official dynamic stage calls changed order or count')
        count = len(self.recorder.actions)
        if self.stage_trace:
            self.stage_trace[-1]['action_end'] = count
        skipped = self.interface.skip_stage(stage_index)
        if type(skipped) is not bool:
            raise ValueError('Official dynamic skip did not return its boolean decision')
        self.stage_trace.append(dict(stage_index=stage_index, skipped=skipped,
                                     action_start=count, action_end=count))
        return skipped

    def finish(self):
        if len(self.stage_trace) != 4:
            raise ValueError('Official generator did not visit all four dynamic stages')
        self.stage_trace[-1]['action_end'] = len(self.recorder.actions)
        return copy.deepcopy(self.stage_trace)


def observing_generator(generator_class, observations):
    """Keep the one official randomized array and return the identical object."""
    class ObservedGenerator(generator_class):
        def randomize_subtask_boundaries(self):
            if observations:
                raise ValueError('Official generator randomized source boundaries more than once')
            result = super().randomize_subtask_boundaries()
            value = np.asarray(result)
            if value.ndim != 3 or value.shape[1:] != (4, 2) or value.dtype.kind not in 'iu':
                raise ValueError('Official randomized dynamic source ranges are invalid')
            observations['randomized_source_subtask_indices'] = value.copy().tolist()
            return result
    return ObservedGenerator


def generate(spec, output_dir, emit, *, verify_execution, validate_dynamic_stages):
    verify_execution(spec)
    execution, request, recipe = spec['execution'], spec['request'], spec['recipe']
    prepared, runtime = execution['mimicgen_prepared'], execution['mimicgen_runtime']
    api = _official_api()
    selected = api.demo_keys(prepared['path'], filter_key=None, n=10)
    if list(selected) != prepared['demo_keys']:
        raise ValueError('Official prepared demo selection differs from the frozen plan')
    source_metadata = api.env_metadata(dataset_path=prepared['path'])
    diagnostics = {}

    def candidate(index, seed, deadline, remaining_bytes):
        env, recorder = None, None
        detail = diagnostics[index] = dict(environment_seed=seed, attempted_candidates=1)
        try:
            config = _config(api, execution, seed)
            if config.experiment.task.gripper is not None:
                raise ValueError('Official default gripper must not be overridden')
            metadata = copy.deepcopy(source_metadata)
            metadata['env_kwargs'].update(dict(config.experiment.task.kwargs))
            if time.monotonic() >= deadline:
                raise CandidateStop('wall_time_budget')
            env = api.create_env(env_meta=metadata, env_name=config.experiment.task.name,
                robot=config.experiment.task.robot, gripper=config.experiment.task.gripper,
                camera_names=list(CAMERAS), camera_height=128, camera_width=128, seed=seed)
            recorder = TaskRecordingEnv(env, max_steps=request['max_steps'],
                max_bytes=remaining_bytes, deadline=deadline,
                expected_gripper=runtime['resolved_gripper_binding'], diagnostics=detail)
            interface = api.make_interface(prepared['interface_name'], prepared['interface_type'], env=env.base_env)
            observations = {}
            generator_class = observing_generator(api.generator, observations)
            generator = generator_class(task_spec=api.task_spec.from_json(config.task.task_spec.dump()),
                dataset_path=prepared['path'], demo_keys=list(selected))
            valid = list(generator.demo_keys)
            if len(valid) < 5 or len(set(valid)) != len(valid) or not set(valid) <= set(selected):
                raise ValueError('Reviewed source-pool gate requires at least five unique valid frozen source keys')
            detail.update(valid_source_demo_keys=valid, excluded_source_demo_keys=sorted(set(selected) - set(valid)))
            parsed = np.asarray(generator.src_subtask_indices)
            if parsed.shape != (len(valid), 4, 2) or parsed.dtype.kind not in 'iu':
                raise ValueError('Official parser dynamic source ranges are invalid')
            parsed = parsed.copy().tolist()
            observed_interface = DynamicStageInterface(interface, recorder)
            result = generator.generate(env=recorder, env_interface=observed_interface,
                select_src_per_subtask=config.experiment.generation.select_src_per_subtask,
                transform_first_robot_pose=config.experiment.generation.transform_first_robot_pose,
                interpolate_from_last_target_pose=config.experiment.generation.interpolate_from_last_target_pose,
                render=False, video_writer=None, pause_subtask=False)
            recorder.check()
            gripper_binding = recorder.gripper_binding
            if gripper_binding is None:
                raise ValueError('Official generator did not initialize its robot binding')
            terminal, final_obs, before_success, final_success = _terminal(env)
            arrays = _arrays(result, recorder, terminal, final_obs, final_success)
            if bool(result['success']) != any(recorder.successes):
                raise ValueError('Official any-step success differs from observed native predicates')
            raw_indices = np.asarray(result['src_demo_inds'])
            if raw_indices.ndim != 1 or raw_indices.dtype.kind not in 'iu':
                raise ValueError('Official source indices must be an integer stage vector')
            indices = raw_indices.tolist()
            if not indices or any(index < 0 or index >= len(valid) for index in indices):
                raise ValueError('Official source indices are outside the filtered demo pool')
            labels = np.asarray(result['src_demo_labels'])
            if labels.shape != (len(recorder.actions), 1) or labels.dtype.kind not in 'iu' or not set(labels.ravel()) <= set(indices):
                raise ValueError('Official per-action source labels differ from selected sources')
            trace = observed_interface.finish()
            stage_record = dict(dynamic_stage_trace=trace,
                executed_stage_indices=[row['stage_index'] for row in trace
                    if not row['skipped'] and row['action_end'] > row['action_start']],
                source_subtask_indices=parsed, **observations,
                source_demo_inds=indices, source_demo_labels=labels.ravel().tolist())
            eligible = validate_dynamic_stages(stage_record, len(recorder.actions), valid)
            detail.update(dynamic_stage_trace=trace,
                executed_stage_indices=stage_record['executed_stage_indices'],
                eligible_source_demo_keys_by_stage=eligible)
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
            provenance = dict(provider=recipe['provider'], generation_method='DEMO_AUGMENT',
                resolved_gripper_binding=gripper_binding, task_id=recipe['task_id'], source_id=source['source_identity']['source']['id'], source_sha256=source['source_identity']['source']['sha256'],
                input_sha256=source['sha256'], prepared_sha256=prepared['sha256'], template_sha256=runtime['template']['sha256'],
                source_demo_keys=keys, source_demo_inds=indices, source_demo_labels=labels.ravel().tolist(),
                valid_source_demo_keys=valid, excluded_source_demo_keys=detail['excluded_source_demo_keys'],
                source_selection=dict(filter_key=None, n=10), new_scene=True, scene=scene,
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
            provenance.update(stage_record)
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

    with native_object_scratch(execution.get("runtime_root"), recipe["task_id"]):
        result = generation_loop(spec, output_dir, report_event, candidate)
    for report in result['candidates']:
        report.update(diagnostics.get(report['index'], {}))
    return result
