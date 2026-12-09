import copy
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from local_platform.generation.acceptance import admission_evidence_fields
from local_platform.data_assets.dataset import atomic_json, publish_dataset, read_episode, source_fingerprint, write_episode
from local_platform.native.content import digest
from local_platform.generation.native import candidate_seed

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('layout_generation_audit',
    ROOT / 'scripts/validation/audit_runtime_layout_generation.py')
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


@pytest.fixture
def run(tmp_path, request):
    parameter = getattr(request, 'param', 10)
    duplicate = parameter == 'identical-byte-alias'
    count = 10 if duplicate else parameter
    partial = count < 10
    stopped = 'wall_time_budget' if partial else 'target_reached'
    out = tmp_path / 'batch' / 'recipe'; data = out / 'data'
    raw = data / 'generation/outputs/gen-test'
    publication = raw / 'publication'
    request = dict(recipe_id='maniskill.PickCube-v1.script.v1', target_episodes=10,
                   max_candidates=12, max_wall_seconds=600, max_steps=10,
                   max_bytes=10_000_000, seed=42, split='TRAIN', source_dataset_id=None,
                   purpose='DATASET')
    execution = {'code_sha256': 'a' * 64}
    recipe = dict(id=request['recipe_id'], provider='maniskill_motionplanning',
                  task_id='PickCube-v1', method='SCRIPT_PLANNER', release='1.0.0',
                  robot_id='panda', identity_sha256='b' * 64, execution=execution,
                  available=True, reason='')
    plan = dict(id='gplan-test', status='READY', request=request, recipe=recipe,
                execution=execution, worker_code_sha256='c' * 64)
    plan['sha256'] = digest(plan)
    task = dict(recipe_id=recipe['id'], provider=recipe['provider'],
                new_request=dict(request),
                output_directory=str(out), worker_code_sha256='c' * 64,
                provider_code_sha256='a' * 64, input_source_key=None,
                execution_identity_sha256='b' * 64)
    reviewed = dict(output_root=str(tmp_path / 'batch'), runtime_root=str(ROOT),
                    worker_code_sha256='c' * 64,
                    provider_code_sha256={recipe['provider']: 'a' * 64})
    paths, candidates, families, aliases = [], [], {}, {}
    for i in range(count):
        cid = f'candidate-{i:06d}'; seed = candidate_seed(42, i)
        arrays = {'command__environment_action': np.zeros((2, 8), np.float32),
                  'obs__qpos': np.zeros((3, 9), np.float32),
                  'obs__qvel': np.zeros((3, 9), np.float32),
                  'obs__rgb_camera': (np.arange(3 * 128 * 128 * 3).reshape(3, 128, 128, 3)
                                      + (0 if duplicate else i) + np.arange(3)[:, None, None, None]).astype(np.uint8),
                  'rewards': np.zeros(2, np.float32), 'terminated': np.array([False, True]),
                  'truncated': np.zeros(2, bool), 'sim_time_ns': np.arange(3) * 50_000_000}
        quality = dict(accepted=True, native_success=True, initial_state_success=False,
                       native_success_definition='ManiSkill evaluate/info.success',
                       complete_episode=True, finite=True, steps=2)
        provenance = dict(generation_spec_sha256=plan['sha256'], recipe_id=recipe['id'],
                          candidate_id=cid, candidate_index=i, seed=seed, generator_release='1.0.0',
                          provider=recipe['provider'], runtime_version='3.0.1')
        meta = dict(task_id=recipe['task_id'], quality=quality, provenance=provenance,
                    profile=dict(control_mode='pd_joint_pos', control_frequency_hz=20, robot_id='panda',
                                 camera_resolution=[128, 128]),
                    source_family_id='raw-family-' + cid, split='TRAIN')
        path = write_episode(raw, cid, arrays, meta)
        family = 'family-' + digest(dict(recipe_id=recipe['id'], release='1.0.0',
                                        task_id=recipe['task_id'], seed=seed))
        fingerprint = source_fingerprint(meta, arrays)
        family = aliases.get(fingerprint, family)
        write_episode(publication, cid, arrays, dict(meta, source_family_id=family))
        families[family] = families['source-' + fingerprint] = 'TRAIN'
        aliases[fingerprint] = family
        candidates.append(dict(candidate_id=cid, index=i, seed=seed, status='accepted',
                               episode_path=path, quality=quality, steps=2))
        paths.append(path)
    manifest = publish_dataset(publication, data / 'datasets', dict(
        id='dataset-gen-test', generation_id='gen-test', lineage_id='gen-test',
        parent_dataset_id=None, source_dataset_id=None, status='PARTIAL' if partial else 'READY', recipe_id=recipe['id'],
        task_id=recipe['task_id'], split='TRAIN', target_episodes=10, attempted_candidates=count,
        rejected_candidates=0, plan_sha256=plan['sha256'], execution=execution,
        quality_origin='native_generation', format_verified=True, native_success_verified=True), paths)
    job = dict(id='gen-test', plan_id='gplan-test', recipe_id=recipe['id'], lineage_id='gen-test',
               retry_of=None, status='partial' if partial else 'succeeded', error=None, finished_at='done',
               dataset_id=manifest['id'], accepted_episodes=count, attempted_candidates=count,
               rejected_candidates=0, stopped_reason=stopped)
    spec = dict(plan, runtime_job_id='gen-test', resume={'completed_indices': [], 'accepted_episodes': 0})
    report = dict(status='partial' if partial else 'passed', job_status=job['status'], gate_modified=False, data_directory=str(data),
                  runtime_root=str(ROOT), generation_id='gen-test', plan_id='gplan-test',
                  job_sha256=digest(job), recipe_id=recipe['id'], method='SCRIPT_PLANNER',
                  plan_sha256=plan['sha256'], identity_sha256='b' * 64, execution=execution,
                  worker_code_sha256='c' * 64, candidate_results=candidates, attempted_candidates=count,
                  rejected_candidates=0, stopped_reason=stopped)
    report.update(AUDIT.helper('validate_generation_capability').check_dataset(data / 'datasets' / manifest['id'], allow_partial=partial))
    admission = admission_evidence_fields(count, 10, shortfall_reason=stopped)
    report.update({k: v for k, v in admission.items() if k != 'status'}, admission_status=admission['status'])
    evidence = {**admission, 'identity_sha256': 'b' * 64,
        'accepted_episodes': count, 'report': str(out / 'report.json'), 'generation_id': 'gen-test',
        'plan_sha256': plan['sha256'], 'dataset_sha256': manifest['sha256'], 'commands': count * 2,
        'worker_code_sha256': 'c' * 64}
    for path, value in {
        data / 'generation/plans/gplan-test.json': plan,
        data / 'generation/jobs/gen-test.json': job, raw / 'spec.json': spec,
        raw / 'candidates.json': candidates,
        raw / 'provider-result.json': dict(candidates=candidates, accepted_episodes=count,
                                          stopped_reason=stopped),
        data / 'generation/source-families.json': families,
        data / 'generation/source-family-aliases.json': aliases,
        out / 'report.json': report,
        out / 'evidence.json': {'schema_version': 'generation-capability-evidence.v1',
                                'recipes': {recipe['id']: evidence}},
    }.items():
        path.parent.mkdir(parents=True, exist_ok=True); atomic_json(path, value)
    return dict(task=task, reviewed=reviewed, frozen=recipe, current=copy.deepcopy(recipe),
                output=out, raw=raw, dataset=data / 'datasets' / manifest['id'])


def invoke(run):
    inputs = AUDIT.Inputs()
    result = AUDIT.audit_task(*(run[k] for k in ('task', 'reviewed', 'frozen', 'current')), inputs)
    inputs.finish()
    return result


def rewrite(path, change):
    value = json.loads(path.read_bytes()); change(value); atomic_json(path, value)


def test_complete_fresh_publication_audit(run):
    result = invoke(run)
    assert result['status'] == 'passed'
    assert result['accepted_episodes'] == 10 and result['commands'] == 20
    assert not result['hdf5_required']
    # Current service normalizes a historical CLI request with this new empty default.
    assert 'resource_instances' not in run['task']['new_request']


@pytest.mark.parametrize('run', [3], indirect=True)
def test_genuine_partial_preserves_original_target_and_counts(run):
    before = {str(p): p.read_bytes() for p in run['output'].rglob('*.json')}
    result = invoke(run)
    assert result['status'] == 'passed' and result['native_result_status'] == 'partial'
    assert result['target_episodes'] == 10 and result['accepted_episodes'] == 3
    assert result['admission_scope']['status'] == 'accepted_partial'
    assert before == {str(p): p.read_bytes() for p in run['output'].rglob('*.json')}


@pytest.mark.parametrize('run', ['identical-byte-alias'], indirect=True)
def test_byte_identical_native_candidates_keep_first_published_family(run):
    result = invoke(run)
    assert result['accepted_episodes'] == 10
    assert len({row['source_family_id'] for row in result['episodes']}) == 1


@pytest.mark.parametrize('run', [3], indirect=True)
def test_specialized_partial_explicitly_rejects_before_rewriting(run):
    run['task']['provider'] = 'robotwin_semantic_roles_expert'
    with pytest.raises(ValueError, match='Unsupported PARTIAL'):
        invoke(run)


@pytest.mark.parametrize('kind', ['runtime', 'request', 'ledger', 'seed', 'worker_spec',
                                  'count', 'family', 'readback', 'evidence', 'partial', 'recipe'])
def test_bound_evidence_tampering_rejected(run, kind):
    if kind == 'runtime':
        run['current']['execution']['python'] = '/unreviewed/python'
    elif kind == 'request':
        run['task']['new_request'] = dict(run['task']['new_request'], target_episodes=9)
    elif kind == 'ledger':
        rewrite(run['raw'] / 'candidates.json', lambda v: v.pop())
    elif kind == 'seed':
        # Even synchronized ledger edits do not get a new permitted seed.
        for path, accessor in [(run['raw'] / 'candidates.json', lambda v: v),
                               (run['raw'] / 'provider-result.json', lambda v: v['candidates']),
                               (run['output'] / 'report.json', lambda v: v['candidate_results'])]:
            rewrite(path, lambda v: accessor(v)[0].update(seed=1))
    elif kind == 'worker_spec':
        rewrite(run['raw'] / 'spec.json', lambda v: v['resume'].update(accepted_episodes=1))
    elif kind == 'count':
        rewrite(run['output'] / 'report.json', lambda v: v.update(accepted_episodes=9))
    elif kind == 'family':
        rewrite(run['output'] / 'data/generation/source-families.json', lambda v: v.update({next(iter(v)): 'DEV'}))
    elif kind == 'readback':
        rewrite(run['output'] / 'report.json', lambda v: v.update(training_reader_transitions=19))
    elif kind == 'evidence':
        rewrite(run['output'] / 'evidence.json', lambda v: v['recipes'][run['task']['recipe_id']].update(commands=1))
    elif kind == 'partial':
        rewrite(run['output'] / 'report.json', lambda v: v.update(status='partial', job_status='partial'))
    elif kind == 'recipe':
        run['frozen']['robot_id'] = 'another_robot'
    with pytest.raises((ValueError, AssertionError)):
        invoke(run)


def test_validly_rehashed_raw_array_tamper_rejected(run):
    path = run['raw'] / 'episodes/candidate-000000.json'
    meta, arrays = read_episode(run['raw'], 'episodes/candidate-000000.json')
    arrays['obs__qpos'][1, 0] = 0.5
    path.unlink(); (run['raw'] / meta['array_file']).unlink()
    write_episode(run['raw'], meta['candidate_id'], arrays, meta)
    with pytest.raises(ValueError, match='Publication array changed'):
        invoke(run)


def test_validly_rehashed_raw_provenance_tamper_rejected(run):
    path = run['raw'] / 'episodes/candidate-000000.json'
    def change(meta):
        meta['provenance']['runtime_version'] = '4.0.0'
        meta['sha256'] = digest({k: v for k, v in meta.items() if k != 'sha256'})
    rewrite(path, change)
    with pytest.raises(ValueError, match='metadata transformation'):
        invoke(run)


def test_input_replacement_after_read_rejected(tmp_path, monkeypatch):
    p = tmp_path / 'file.json'; p.write_text('{}')
    original_stamp = AUDIT.stamp(p)
    monkeypatch.setattr(AUDIT, 'stamp', lambda _: original_stamp)
    inputs = AUDIT.Inputs(); inputs.json(p)
    p.unlink(); p.write_text('{}')
    with pytest.raises(ValueError, match='changed'):
        inputs.finish()


def test_symlink_source_rejected(tmp_path):
    real = tmp_path / 'real'; real.write_text('{}')
    link = tmp_path / 'link'; link.symlink_to(real)
    with pytest.raises(ValueError, match='symlink'):
        AUDIT.Inputs().json(link)


def test_duplicate_json_keys_rejected(tmp_path):
    p = tmp_path / 'file.json'; p.write_text('{"status":1,"status":2}')
    with pytest.raises(ValueError, match='Duplicate JSON'):
        AUDIT.Inputs().json(p)


@pytest.mark.parametrize('mutation', ['copied_array', 'copied_manifest', 'extra_file', 'source_binding'])
def test_frozen_source_inventory_tamper_rejected(run, tmp_path, mutation):
    import shutil
    original = run['dataset']
    destination = tmp_path / 'isolated-data/datasets/dataset-gen-test'
    shutil.copytree(original, destination)
    manifest = json.loads((original / 'manifest.json').read_bytes())
    reference = {'directory': str(original), 'dataset_id': manifest['id'],
                 'manifest_sha256': manifest['sha256'], 'manifest_file_sha256': AUDIT.sha(original / 'manifest.json'),
                 'files': [{'relative_path': p.relative_to(original).as_posix(),
                            'bytes': p.stat().st_size, 'sha256': AUDIT.sha(p)}
                           for p in original.rglob('*') if p.is_file()]}
    task = {'input_source_key': 'pinned-source'}
    spec = {'source': {'directory': str(destination), 'dataset_id': manifest['id'], 'manifest': manifest},
            'request': {'source_dataset_id': manifest['id']}}
    if mutation == 'copied_array':
        with (destination / 'episodes/candidate-000000.npz').open('ab') as f:
            f.write(b'tamper')
    elif mutation == 'copied_manifest':
        rewrite(destination / 'manifest.json', lambda v: v.update(target_episodes=9))
    elif mutation == 'extra_file':
        (destination / 'unreviewed.txt').write_text('extra')
    elif mutation == 'source_binding':
        spec['source']['manifest'] = dict(manifest, sha256='0' * 64)
    with pytest.raises(ValueError):
        AUDIT.check_source(AUDIT.Inputs(), task, {'source_inputs': {'pinned-source': reference}}, spec,
                           tmp_path / 'isolated-data')


def test_no_native_or_output_on_unreviewed_plan(tmp_path):
    p = tmp_path / 'plan.json'; p.write_text('{}')
    with pytest.raises(ValueError, match='digest differs'):
        AUDIT.audit(p, '0' * 64, p, AUDIT.sha(p))


def test_adjust_location_parameter_does_not_bypass_reviewed_asset_identity(tmp_path):
    adjust = AUDIT.helper('runtime_layout_adjust_terminal')
    binding = {'schema_version': 'robotwin-adjust-semantic-assets.v1', 'source_path': str(tmp_path),
               'task_id': 'adjust_bottle', 'robot_id': 'aloha-agilex', 'files': {}}
    for name in adjust.FILE_SHA:
        file = tmp_path / name; file.parent.mkdir(parents=True, exist_ok=True); file.write_text('{}')
        binding['files'][name] = {'size_bytes': 2, 'sha256': AUDIT.sha(file)}
    binding['sha256'] = adjust.digest(binding)
    execution = {'source_path': str(tmp_path), adjust.FIELD: binding}
    with pytest.raises(ValueError, match='outside independent reviewed identity'):
        adjust.verify_binding(execution, tmp_path)
    with pytest.raises(ValueError, match='source location'):
        adjust.verify_binding(execution, tmp_path / 'other')


def test_adjust_outward_bounds_and_unproved_numerics_reject():
    adjust = AUDIT.helper('runtime_layout_adjust_terminal')
    # Reviewed independent outward-rounding calculation remains conservative.
    model = {'functional_matrix': [[[1, 0, 0, 0], [0, 1, 0, .1],
                                    [0, 0, 1, 0], [0, 0, 0, 1]]], 'scale': [1, 1, 1]}
    result = adjust.functional_xz_bounds(np.array([.25, 0, 1., 1, 0, 0, 0], np.float32), model)
    assert result['x']['lower'] < .25 < result['x']['upper']
    assert result['z']['lower'] < 1 < result['z']['upper']
    with pytest.raises(ValueError, match='quaternion norm'):
        adjust.functional_xz_bounds(np.zeros(7, np.float32), model)
