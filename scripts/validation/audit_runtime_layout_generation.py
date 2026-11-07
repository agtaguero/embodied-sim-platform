#!/usr/bin/env python3
"""Read-only, fail-closed audit of explicitly reviewed post-layout generation.

No native engine, generator, service, installation, export or gate update runs.
An accepted result certifies stored evidence and the stated source-conditioned
checks, not independent simulator replay or unrecorded physical causality.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import numpy as np
from local_platform.generation.dataset import (
    canonical, digest, read_episode, read_manifest, source_fingerprint)
from local_platform.generation.native import candidate_seed

STORAGE = {'sha256', 'schema_version', 'array_file', 'array_sha256', 'size_bytes',
           'arrays', 'T', 'uncompressed_bytes', 'candidate_id'}
RT_EXPERTS = {'robotwin_expert', 'robotwin_adjust_bottle_expert', 'robotwin_semantic_roles_expert'}
SPECIALIZED = {
    'maniskill_native_augmentation': ('validate_native_augmentation', 'check_dataset', True),
    'maniskill_native_port_mujoco': ('validate_native_task_port', 'audit', False),
    'maniskill_native_port_isaacsim': ('validate_native_task_port', 'audit', False),
    'robotwin_native_port_mujoco': ('validate_robotwin_task_port', 'audit', True),
    'robotwin_native_port_isaacsim': ('validate_robotwin_task_port', 'audit', True),
    'robotwin_native_augmentation': ('validate_robotwin_augmentation', 'check_dataset', True),
}
PROVIDERS = RT_EXPERTS | set(SPECIALIZED) | {'maniskill_motionplanning', 'portable_mujoco', 'portable_isaacsim'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def contained(path, root):
    path, root = Path(path).absolute(), Path(root).resolve()
    require(path == path.resolve(strict=True), 'Symlink or noncanonical input: ' + str(path))
    require(path == root or root in path.parents, 'Input escaped reviewed directory: ' + str(path))
    return path


def stamp(path):
    s = Path(path).stat()
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


class Inputs:
    """Full file hashes plus inode/time stability, including repeated readers."""
    def __init__(self):
        self.files = {}

    def file(self, path, expected=None):
        path = Path(path).absolute()
        require(path == path.resolve(strict=True) and path.is_file(), 'Nonregular/symlink input')
        before = stamp(path)
        actual = sha(path)
        require(before == stamp(path), 'Input changed during read: ' + str(path))
        if expected is not None:
            require(actual == expected, 'File digest differs: ' + str(path))
        row = {'sha256': actual, 'bytes': before[3], 'stamp': before}
        if str(path) in self.files:
            require(self.files[str(path)] == row, 'Input changed between reads: ' + str(path))
        self.files[str(path)] = row
        return actual

    def json(self, path, expected=None):
        self.file(path, expected)
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result, 'Duplicate JSON key: ' + key)
                result[key] = value
            return result
        result = json.loads(Path(path).read_bytes(), object_pairs_hook=unique,
                            parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))
        require(stamp(path) == self.files[str(Path(path).absolute())]['stamp'], 'JSON changed during read')
        return result

    def episode(self, directory, relative):
        path = contained(Path(directory) / relative, directory)
        meta = self.json(path)
        self.file(contained(Path(directory) / meta['array_file'], directory), meta['array_sha256'])
        loaded, arrays = read_episode(directory, relative)
        require(loaded == meta, 'Episode changed between index reads')
        return meta, arrays

    def finish(self):
        for path, row in self.files.items():
            require(stamp(path) == row['stamp'], 'Audit input changed: ' + path)
        return {path: {k: v for k, v in row.items() if k != 'stamp'} for path, row in self.files.items()}


def helper(name):
    path = Path(__file__).with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('runtime_audit_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compare_copies(raw_meta, raw_arrays, published_meta, published_arrays):
    allowed = STORAGE | {'source_family_id', 'split'}
    require({k: v for k, v in raw_meta.items() if k not in allowed} ==
            {k: v for k, v in published_meta.items() if k not in allowed},
            'Unauthorized publication metadata transformation')
    require(raw_meta['candidate_id'] == published_meta['candidate_id'] and
            raw_meta['T'] == published_meta['T'], 'Publication candidate/T changed')
    require(set(raw_arrays) == set(published_arrays), 'Publication array keys changed')
    for key, value in raw_arrays.items():
        other = published_arrays[key]
        require(value.dtype == other.dtype and value.shape == other.shape and
                value.tobytes() == other.tobytes(), 'Publication array changed: ' + key)


def verify_ledger(ledger, report, provider, job, spec):
    require(ledger == report['candidate_results'] == provider['candidates'], 'Candidate ledgers differ')
    require(0 < len(ledger) <= spec['request']['max_candidates'], 'Candidate budget differs')
    portable = spec['recipe']['provider'].startswith('portable_')
    for index, row in enumerate(ledger):
        seed = spec['request']['seed'] + index if portable else candidate_seed(spec['request']['seed'], index)
        require(type(row.get('index')) is int and row['index'] == index and
                row['candidate_id'] == f'candidate-{index:06d}' and
                type(row.get('seed')) is int and row['seed'] == seed, 'Candidate identity/seed differs')
        require(row['status'] in {'accepted', 'rejected'} and
                row.get('reason') != 'native_execution_error', 'Invalid/native-error candidate')
        if row['status'] == 'rejected':
            require(isinstance(row.get('reason'), str) and bool(row['reason']), 'Rejected candidate lacks a reason')
    accepted = [row for row in ledger if row['status'] == 'accepted']
    partial = report['status'] == 'partial'
    target = spec['request']['target_episodes']
    require(0 < len(accepted) < target if partial else len(accepted) == target, 'Formal actual count/status differs')
    for record in (job, report):
        require(record['accepted_episodes'] == len(accepted) and record['attempted_candidates'] == len(ledger)
                and record['rejected_candidates'] == len(ledger) - len(accepted), 'Candidate counts differ')
    require(provider['accepted_episodes'] == len(accepted) and
            provider['stopped_reason'] == job['stopped_reason'] == report['stopped_reason'],
            'Provider completion differs')
    allowed_stops = {'candidate_budget', 'wall_time_budget', 'wall_budget', 'byte_budget'} if partial else {'target_reached'}
    require(provider['stopped_reason'] in allowed_stops, 'Unreviewed provider stop reason')
    if provider['stopped_reason'] == 'candidate_budget':
        require(len(ledger) == spec['request']['max_candidates'], 'Candidate budget was not exhausted')
    return accepted


def check_source(inputs, task, plan, spec, data):
    key = task.get('input_source_key')
    if not key:
        require(not spec.get('source') and not spec['request'].get('source_dataset_id'), 'Unexpected source')
        return None
    reference = plan['source_inputs'][key]
    original = Path(reference['directory'])
    copied = contained(data / 'datasets' / reference['dataset_id'], data)
    require(spec['source']['directory'] == str(copied) and
            spec['source']['dataset_id'] == spec['request']['source_dataset_id'] == reference['dataset_id'],
            'Source location/ID differs from reviewed copy')
    expected_names = {entry['relative_path'] for entry in reference['files']}
    for directory in (original, copied):
        actual = {p.relative_to(directory).as_posix() for p in directory.rglob('*') if p.is_file()}
        require(actual == expected_names, 'Source file inventory differs')
        for entry in reference['files']:
            path = contained(directory / entry['relative_path'], directory)
            inputs.file(path, entry['sha256'])
            require(path.stat().st_size == entry['bytes'], 'Source byte count differs')
        manifest = read_manifest(directory)
        require(manifest['sha256'] == reference['manifest_sha256'] and
                manifest == spec['source']['manifest'], 'Frozen source manifest differs')
    inputs.file(copied / 'manifest.json', reference['manifest_file_sha256'])
    return copied


def episode_semantics(meta, arrays, spec, source):
    provider, profile, quality = spec['recipe']['provider'], meta['profile'], meta['quality']
    if provider.startswith('portable_'):
        return helper('runtime_layout_portable_audit').audit_episode(meta, arrays, spec, source)
    if provider in RT_EXPERTS:
        dense = helper('verify_robotwin_retained')
        dense.check_completion_flags(meta, arrays)
        result = dense.check_dense_padding(meta, arrays)
        require(quality.get('initial_state_success') is False and quality.get('complete_episode') is True
                and quality.get('finite') is True and quality.get('native_success_definition') ==
                'plan_success AND check_success AND planned_joints_legal', 'RoboTwin native success contract differs')
        excess = quality['planned_joint_max_excess']
        require(np.isfinite(excess) and excess <= 0, 'Illegal RoboTwin planned joints')
        frequency = profile['physics_frequency_hz']
        require(abs(frequency - 250) < .01, 'RoboTwin physics frequency differs')
        np.testing.assert_allclose(arrays['sim_time_ns'], np.r_[0, np.cumsum(arrays['command__valid_substeps'].sum(1))]
                                   / frequency * 1e9, rtol=0, atol=2)
        width = len(profile['joint_order'])
        require(arrays['obs__joint_position'].shape == arrays['obs__joint_velocity'].shape ==
                (meta['T'] + 1, width), 'RoboTwin observed joint layout differs')
        for field in ('state__actor_pose_wxyz', 'state__robot_base_pose_wxyz'):
            value = arrays[field]
            require(value.dtype == np.float32 and value.ndim == 3 and value.shape[0] == meta['T'] + 1
                    and value.shape[-1] == 7, 'RoboTwin native pose layout differs')
            np.testing.assert_allclose(np.linalg.norm(value[..., 3:], axis=-1), 1, rtol=0, atol=2e-5)
        require(meta['provenance'].get('provider') == ('robotwin_semantic_roles_expert'
                if provider == 'robotwin_semantic_roles_expert' else 'robotwin_expert'), 'RoboTwin provider lineage differs')
        identity = meta['provenance']['source']
        require(identity.get('source_path') == spec['execution']['source_path'] and
                identity.get('revision') == spec['execution']['source_commit'] and
                identity.get('assets') == spec['execution']['asset_identity'] and
                identity.get('tracked_source_clean') is True, 'RoboTwin source provenance differs')
        if provider == 'robotwin_adjust_bottle_expert':
            result['terminal'] = helper('runtime_layout_adjust_terminal').certify_terminal(
                spec['recipe']['id'], profile, arrays, quality, spec['execution'],
                spec_sha256=spec['sha256'], source_path=spec['execution']['source_path'])
        return result
    if provider == 'maniskill_motionplanning':
        helper('verify_robotwin_retained').check_completion_flags(meta, arrays)
        require(quality.get('native_success_definition') == 'ManiSkill evaluate/info.success' and
                quality.get('initial_state_success') is False and quality.get('complete_episode') is True
                and quality.get('finite') is True, 'ManiSkill native success contract differs')
        require(profile['control_mode'] == 'pd_joint_pos' and profile['control_frequency_hz'] == 20 and
                profile['robot_id'] == spec['recipe']['robot_id'] and profile['camera_resolution'] == [128, 128],
                'ManiSkill native control differs')
        width = 7 if profile['robot_id'] == 'panda_stick' else 8
        joints = 7 if width == 7 else 9
        require(arrays['command__environment_action'].shape == (meta['T'], width) and
                arrays['command__environment_action'].dtype == np.float32 and
                arrays['obs__qpos'].shape == arrays['obs__qvel'].shape == (meta['T'] + 1, joints),
                'ManiSkill command/observation layout differs')
        rgb = [v for k, v in arrays.items() if k.startswith('obs__rgb_')]
        require(rgb and all(v.shape == (meta['T'] + 1, 128, 128, 3) and v.dtype == np.uint8 for v in rgb),
                'ManiSkill native RGB layout differs')
        np.testing.assert_array_equal(arrays['sim_time_ns'], np.arange(meta['T'] + 1) * 50_000_000)
        require(meta['provenance']['provider'] == provider and meta['provenance']['runtime_version'] == '3.0.1',
                'ManiSkill provider/runtime provenance differs')
        return {'native_recorded_predicate_verified': True,
                'independent_full_task_predicate_recomputed': False}
    require(provider in SPECIALIZED, 'Unsupported provider')
    return {'dataset_level_specialized_audit_required': True}


def audit_task(task, reviewed, frozen, current, inputs):
    rid, provider_name = task['recipe_id'], task['provider']
    require(provider_name in PROVIDERS and frozen['id'] == current['id'] == rid, 'Recipe/provider not reviewed')
    require(frozen['identity_sha256'] == current['identity_sha256'] and frozen['execution'] == current['execution'],
            'Current runtime identity differs from frozen catalog')
    if 'execution_identity_sha256' in task:
        require(task['execution_identity_sha256'] == frozen['identity_sha256'], 'Task frozen identity differs')
    output = contained(task['output_directory'], reviewed['output_root'])
    require(output != Path(reviewed['output_root']), 'Task requires its own output directory')
    data = contained(output / 'data', output)
    report = inputs.json(output / 'report.json')
    partial = report.get('status') == 'partial'
    require((report.get('status'), report.get('job_status')) in {('passed', 'succeeded'), ('partial', 'partial')},
            'Incomplete or failed native result')
    require(not partial or provider_name not in (set(SPECIALIZED) | {'robotwin_semantic_roles_expert'}),
            'Unsupported PARTIAL specialized audit; no status/count rewriting is permitted')
    require(report.get('gate_modified') is False and not report.get('error') and
            report['data_directory'] == str(data) and report['runtime_root'] == reviewed['runtime_root'],
            'Validator scope/error/path differs')
    jobid, planid = report['generation_id'], report['plan_id']
    require(Path(jobid).name == jobid and jobid.startswith('gen-') and
            Path(planid).name == planid and planid.startswith('gplan-'), 'Invalid job/plan ID')
    plan = inputs.json(data / 'generation/plans' / (planid + '.json'))
    require(plan['sha256'] == digest({k: v for k, v in plan.items() if k != 'sha256'}), 'Plan checksum differs')
    from local_platform.generation.models import GenerationRequest
    expected_request = GenerationRequest.model_validate(task['new_request']).model_dump()
    require(plan['request'] == expected_request and plan['request']['target_episodes'] >= 10 and
            plan['status'] == 'READY', 'Plan request/formal scope differs')
    require(plan['recipe']['id'] == rid and plan['recipe']['provider'] == provider_name and
            plan['recipe']['identity_sha256'] == frozen['identity_sha256'] and
            plan['execution'] == plan['recipe']['execution'] == frozen['execution'], 'Plan execution/recipe differs')
    require({k: v for k, v in plan['recipe'].items() if k not in {'available', 'reason'}} ==
            {k: v for k, v in frozen.items() if k not in {'available', 'reason'}}, 'Frozen recipe semantics differ')
    require(plan['worker_code_sha256'] == task['worker_code_sha256'] == reviewed['worker_code_sha256'] and
            plan['execution']['code_sha256'] == task['provider_code_sha256'] ==
            reviewed['provider_code_sha256'][provider_name], 'Plan code closure differs')
    directory = contained(data / 'generation/outputs' / jobid, data)
    spec = inputs.json(directory / 'spec.json')
    require(spec == dict(plan, runtime_job_id=jobid, resume={'completed_indices': [], 'accepted_episodes': 0}),
            'Worker spec differs or resumed/retried')
    job = inputs.json(data / 'generation/jobs' / (jobid + '.json'))
    require(job['id'] == jobid and job['plan_id'] == planid and job['recipe_id'] == rid and
            job['lineage_id'] == jobid and job.get('retry_of') is None and job['status'] == report['job_status']
            and job.get('error') is None and job.get('finished_at') and digest(job) == report['job_sha256'],
            'Final job binding differs')
    for key, expected in {'recipe_id': rid, 'method': plan['recipe']['method'], 'plan_sha256': plan['sha256'],
                          'identity_sha256': frozen['identity_sha256'], 'execution': frozen['execution'],
                          'worker_code_sha256': plan['worker_code_sha256']}.items():
        require(report.get(key) == expected, 'Report binding differs: ' + key)
    ledger = inputs.json(directory / 'candidates.json')
    provider = inputs.json(directory / 'provider-result.json')
    accepted = verify_ledger(ledger, report, provider, job, spec)
    dataset = contained(data / 'datasets' / ('dataset-' + jobid), data)
    inputs.file(dataset / 'manifest.json')
    manifest = read_manifest(dataset)
    expected = dict(id='dataset-' + jobid, generation_id=jobid, lineage_id=jobid, parent_dataset_id=None,
                    source_dataset_id=plan['request'].get('source_dataset_id'), status='PARTIAL' if partial else 'READY', recipe_id=rid,
                    task_id=plan['recipe']['task_id'], split=plan['request']['split'],
                    target_episodes=plan['request']['target_episodes'], accepted_episodes=len(accepted),
                    attempted_candidates=len(ledger), rejected_candidates=len(ledger)-len(accepted),
                    plan_sha256=plan['sha256'], execution=plan['execution'], quality_origin='native_generation',
                    format_verified=True, native_success_verified=True)
    require(all(manifest.get(k) == v for k, v in expected.items()), 'Manifest execution/count/lineage differs')
    require(job['dataset_id'] == report['dataset_id'] == manifest['id'] and
            report['dataset_sha256'] == manifest['sha256'], 'Published dataset identity differs')
    source = check_source(inputs, task, reviewed, spec, data)
    families = inputs.json(data / 'generation/source-families.json')
    aliases = inputs.json(data / 'generation/source-family-aliases.json')
    by_id = {row['candidate_id']: row for row in accepted}
    require([e['candidate_id'] for e in manifest['episodes']] == list(by_id), 'Episode membership/order differs')
    source_by_sha = {e['sha256']: e for e in spec.get('source', {}).get('manifest', {}).get('episodes', [])}
    rows, total_bytes, expected_aliases = [], 0, {}
    for entry in manifest['episodes']:
        cid = entry['candidate_id']; candidate = by_id[cid]
        require(entry['path'] == candidate['episode_path'] == f'episodes/{cid}.json', 'Candidate path differs')
        meta, arrays = inputs.episode(dataset, entry['path'])
        raw, raw_arrays = inputs.episode(directory, entry['path'])
        published, published_arrays = inputs.episode(directory / 'publication', entry['path'])
        compare_copies(raw, raw_arrays, published, published_arrays)
        require(meta == published, 'Canonical metadata differs from publication')
        for relative in (entry['path'], meta['array_file']):
            require(inputs.file(dataset / relative) == inputs.file(directory / 'publication' / relative),
                    'Canonical file differs from publication')
            total_bytes += (dataset / relative).stat().st_size
        require(all(entry.get(k) == meta[k] for k in ('candidate_id', 'sha256', 'T', 'source_family_id', 'split')),
                'Manifest entry differs')
        require(meta['quality'] == candidate['quality'] and meta['quality'].get('accepted') is True and
                meta['quality'].get('native_success') is True and meta['quality'].get('steps') == meta['T']
                and 0 < meta['T'] <= plan['request']['max_steps'], 'Candidate quality/step budget differs')
        p = meta['provenance']
        if provider_name.startswith('portable_'):
            require(p.get('plan_sha256') == plan['sha256'], 'Portable plan provenance differs')
        else:
            require(p.get('generation_spec_sha256') == plan['sha256'] and p.get('recipe_id') == rid and
                    p.get('candidate_id') == cid and p.get('candidate_index') == candidate['index'] and
                    p.get('seed') == candidate['seed'] and p.get('generator_release') == plan['recipe'].get('release'),
                    'Episode execution/seed provenance differs')
            require(candidate['steps'] == meta['T'], 'Candidate step count differs')
        if source:
            selected = source_by_sha.get(p.get('source_episode_sha256'))
            require(selected is not None, 'Unknown source episode lineage')
            source_entries = spec['source']['manifest']['episodes']
            source_index = candidate['index']
            if provider_name.startswith('robotwin_native_port_'):
                require(plan['request']['max_candidates'] <= len(source_entries), 'Finite source replay repeated')
                source_index += plan['request']['seed']
            require(selected == source_entries[source_index % len(source_entries)],
                    'Source episode selection differs from frozen candidate schedule')
            expected_family = selected['source_family_id']
            require(meta['split'] == selected['split'] == plan['request']['split'], 'Source split changed')
        else:
            expected_family = 'family-' + digest({'recipe_id': rid, 'release': plan['recipe'].get('release'),
                'task_id': plan['recipe']['task_id'], 'seed': candidate['seed']})
        fingerprint = source_fingerprint(meta, arrays)
        if not source:
            # Publishing identical bytes keeps the first candidate's family.
            expected_family = expected_aliases.setdefault(fingerprint, expected_family)
        require(meta['source_family_id'] == expected_family and aliases.get(fingerprint) == expected_family and
                families.get(expected_family) == families.get('source-' + fingerprint) == plan['request']['split'],
                'Source family reservation/alias differs')
        semantics = episode_semantics(meta, arrays, spec, source)
        rows.append({'candidate_id': cid, 'sha256': meta['sha256'], 'array_sha256': meta['array_sha256'],
                     'steps': meta['T'], 'source_family_id': expected_family, 'checks': semantics})
    require(total_bytes == manifest['size_bytes'] <= plan['request']['max_bytes'], 'Published byte budget differs')
    expected_names = {f'episodes/{cid}{suffix}' for cid in by_id for suffix in ('.json', '.npz')}
    for directory_to_check, extra in ((dataset, {'manifest.json'}), (directory / 'publication', set())):
        names = {p.relative_to(directory_to_check).as_posix() for p in directory_to_check.rglob('*') if p.is_file()}
        require(names == expected_names | extra, 'Undeclared publication files')
    raw_names = {p.relative_to(directory).as_posix() for p in (directory / 'episodes').rglob('*') if p.is_file()}
    require(raw_names == expected_names, 'Unledgered raw episodes')
    readback = helper('validate_generation_capability').check_dataset(dataset, allow_partial=partial)
    require(all(report.get(k) == v for k, v in readback.items()), 'Fresh training readback differs from report')
    from local_platform.generation.acceptance import admission_evidence_fields
    evidence = inputs.json(output / 'evidence.json')
    admission = admission_evidence_fields(len(accepted), plan['request']['target_episodes'],
                                         shortfall_reason=job['stopped_reason'] or 'target_not_reached')
    expected_evidence = {**admission,
        'identity_sha256': report['identity_sha256'], 'accepted_episodes': len(accepted),
        'report': str(output / 'report.json'), 'generation_id': jobid, 'plan_sha256': plan['sha256'],
        'dataset_sha256': manifest['sha256'], 'commands': readback['commands'],
        'worker_code_sha256': plan['worker_code_sha256']}
    require(evidence.get('schema_version') == 'generation-capability-evidence.v1' and
            evidence.get('recipes') == {rid: expected_evidence}, 'Emitted admission evidence differs')
    require(report.get('admission_status') == admission['status'] and all(
            report.get(key) == value for key, value in admission.items() if key != 'status'),
            'Validator formal/partial admission scope differs')
    specialized = None
    if provider_name in SPECIALIZED:
        module, function, needs_source = SPECIALIZED[provider_name]
        specialized = getattr(helper(module), function)(dataset, source) if needs_source else getattr(helper(module), function)(dataset)
    elif provider_name == 'robotwin_semantic_roles_expert':
        specialized = helper('audit_robotwin_semantic_roles').audit(dataset, directory / 'spec.json', output / 'report.json')
    elif provider_name == 'robotwin_adjust_bottle_expert':
        require(provider.get('execution_provider') == provider_name and provider.get('semantic_asset_verification') == {
            'binding': spec['execution']['robotwin_adjust_semantic_assets'], 'checks': {
                'before_delegate': 1, 'after_delegate': 1, 'before_candidate': len(ledger), 'after_candidate': len(ledger)}},
            'Adjust wrapper semantic boundary verification differs')
    return {'status': 'passed', 'recipe_id': rid, 'provider': provider_name,
            'dataset': str(dataset), 'dataset_sha256': manifest['sha256'], 'accepted_episodes': len(accepted),
            'attempted_candidates': len(ledger), 'commands': readback['commands'], 'episodes': rows,
            'target_episodes': plan['request']['target_episodes'], 'native_result_status': report['status'],
            'admission_scope': admission,
            'specialized': specialized, 'hdf5_required': False,
            'limits': 'Stored native predicate and source-conditioned evidence; no independent simulator replay.'}


def audit(plan_path, plan_sha256, catalog_path, catalog_sha256, recipe_ids=None):
    inputs = Inputs()
    for name in ('audit_runtime_layout_generation', 'runtime_layout_adjust_terminal', 'runtime_layout_portable_audit',
                 'verify_robotwin_retained', 'validate_generation_capability', 'audit_robotwin_semantic_roles',
                 *(module for module, _, _ in SPECIALIZED.values())):
        inputs.file(Path(__file__).with_name(name + '.py'))
    reviewed = inputs.json(plan_path, plan_sha256)
    frozen_catalog = inputs.json(catalog_path, catalog_sha256)
    require(reviewed.get('schema_version', '').startswith('runtime-layout-revalidation-plan.'), 'Unknown reviewed plan')
    if reviewed.get('fresh_catalog'):
        require(reviewed['fresh_catalog']['path'] == str(Path(catalog_path).resolve()) and
                reviewed['fresh_catalog']['sha256'] == catalog_sha256, 'Plan/catalog reference differs')
    require(Path(reviewed['runtime_root']).resolve() == ROOT, 'Audit must run in reviewed canonical checkout')
    os.environ['SIM_PLATFORM_RUNTIME_ROOT'] = reviewed['runtime_root']
    from local_platform.generation import catalog, provider_registry, worker
    inputs.file(catalog.EVIDENCE_PATH)
    inputs.file(ROOT / 'docs/validation/validation-generation-capabilities.json')
    require(worker.code_identity() == reviewed['worker_code_sha256'], 'Current worker closure differs')
    for relative, expected in reviewed['code_files_sha256'].items():
        inputs.file(contained(ROOT / relative, ROOT), expected)
    for provider, expected in reviewed['provider_code_sha256'].items():
        require(provider_registry.code_identity(provider) == expected, 'Current provider closure differs: ' + provider)
    tasks = {row['recipe_id']: row for row in reviewed['tasks']}
    require(len(tasks) == len(reviewed['tasks']), 'Duplicate reviewed task')
    selected = list(recipe_ids or tasks)
    require(selected and len(selected) == len(set(selected)) and set(selected) <= set(tasks), 'Unreviewed/duplicate selection')
    frozen = {row['id']: row for row in frozen_catalog['items']}
    current = {row['id']: row for row in catalog.get_catalog({}, refresh=True, recipe_ids=selected)['items']}
    rows = []
    for rid in selected:
        try:
            rows.append(audit_task(tasks[rid], reviewed, frozen[rid], current[rid], inputs))
        except Exception as exc:
            rows.append({'recipe_id': rid, 'status': 'failed', 'error_type': type(exc).__name__, 'error': str(exc)})
    require(worker.code_identity() == reviewed['worker_code_sha256'], 'Worker changed during audit')
    for provider, expected in reviewed['provider_code_sha256'].items():
        require(provider_registry.code_identity(provider) == expected, 'Provider changed during audit')
    return {'schema_version': 'runtime-layout-generation-independent-audit.v1',
            'status': 'passed' if all(row['status'] == 'passed' for row in rows) else 'failed',
            'reviewed_plan_sha256': plan_sha256, 'frozen_catalog_sha256': catalog_sha256,
            'scope_recipes': len(selected), 'full_plan_coverage': set(selected) == set(tasks),
            'native_executions': 0, 'gate_written': False, 'recipes': rows, 'input_files': inputs.finish()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('plan', 'catalog', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--plan-sha256', required=True)
    parser.add_argument('--catalog-sha256', required=True)
    parser.add_argument('--recipe-id', action='append')
    args = parser.parse_args(argv)
    require(not args.output.exists() and not args.output.is_symlink(), 'Use a new audit output path')
    require(args.output.resolve() not in {ROOT / 'config/generation/capability-gate.json',
            ROOT / 'docs/validation/validation-generation-capabilities.json'}, 'Audit cannot write gates')
    started = time.monotonic()
    try:
        result = audit(args.plan, args.plan_sha256, args.catalog, args.catalog_sha256, args.recipe_id)
    except Exception as exc:
        result = {'status': 'failed', 'error_type': type(exc).__name__, 'error': str(exc),
                  'native_executions': 0, 'gate_written': False}
    result.update(seconds=time.monotonic() - started, auditor_sha256=sha(__file__))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({'status': result['status'], 'output': str(args.output)}))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
