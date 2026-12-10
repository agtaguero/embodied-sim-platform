"""Read current native invocations from one SQLite report snapshot.

No simulator, current model admission or asset probe runs here. Latest whole
invocations supersede earlier attempts; completed prefixes from different retries
are never combined. Missing initial-condition evidence suppresses score deltas.
"""
from collections import Counter
from copy import deepcopy
import json

from local_platform.evaluation_protocols import digest
from local_platform.native.serial_identity import serial_identity
from .native_identity import libero_implementation, model_display, robocasa_asset_proof
from local_platform.native.execution_service import NativeExecutionService, remote_active_streams, stream_busy
from local_platform.evaluation.comparison.service import CONDITION_AXES, DENOMINATORS, STATUSES, _AxisValues, _CaseConditions, _CaseSinkError, _check_digest, _hash, _pick, _require

# Stable source identifiers map to fixed SQL namespaces and HTTP namespaces.
SOURCES = {
    'libero_native': ('libero', 'libero'),
    'robodojo_native': ('robodojo', 'robodojo'),
    'maniskill_native': ('maniskill', 'maniskill'),
    'simpler_native': ('simpler', 'simpler'),
    'robotwin_serial_native': ('robotwin_serial', 'robotwin-serial'),
    'robocasa_serial_native': ('robocasa_serial', 'robocasa-serial'),
}
SCHEMAS = {
    'libero': 'libero-native-preflight.v1', 'robodojo': 'robodojo-preflight.v2',
    'maniskill': 'maniskill-native-preflight.v1', 'simpler': 'simpler-native-preflight.v1',
    'robotwin_serial': 'robotwin-serial-preflight.v1', 'robocasa_serial': 'robocasa-native-sequence-preflight.v1',
}
NATIVE_FIELDS = {
    'libero': ('inputs', 'driver', 'ffmpeg', 'implementation'),
    'robodojo': ('assets_sha256', 'layouts', 'robot_configs', 'runtimes', 'source', 'tasks', 'implementation'),
    'maniskill': ('runtime', 'sources', 'driver', 'native_packages', 'external_assets', 'physx_library', 'implementation'),
    'simpler': ('assets', 'driver', 'native_code', 'runtimes', 'sources', 'tools', 'implementation'),
    'robotwin_serial': ('native', 'driver', 'ffmpeg', 'implementation'),
    'robocasa_serial': ('native', 'driver', 'ffmpeg', 'implementation'),
}
MODEL_FIELDS = {
    'libero': ('model', 'admission'),
    'robodojo': ('checkpoint_sha256', 'policy_source_sha256', 'tokenizer_sha256'),
    'maniskill': ('bindings',), 'simpler': ('models',),
    'robotwin_serial': ('binding',), 'robocasa_serial': ('binding',),
}
INITIAL_EVIDENCE = {
    'libero': 'initial_state_sha256', 'robodojo': 'layout_sha256',
    'maniskill': 'native_episode_seed', 'simpler': 'native_episode_id',
    'robotwin_serial': 'seed', 'robocasa_serial': 'initial_state_sha256',
}
CAMERAS = {'libero': 'agentview', 'maniskill': 'native_render', 'simpler': '3rd_view_camera',
           'robotwin_serial': 'head_camera', 'robocasa_serial': 'agentview_left'}
ACTUAL_CONDITIONS = ('native_episode_seed', 'native_episode_id', 'layout_id', 'layout_sha256',
                     'native_reset_sha256', 'object_xy', 'seed', 'instruction', 'reference_state_sha256', 'initial_state_sha256')


def frozen(row, source):
    namespace, _ = SOURCES[source]
    value = json.loads(row['document'])
    _require(digest(value) == row['sha256'] and value['id'] == row['id'], '原生冻结执行摘要不匹配')
    plan, contract, preflight = (value[key] for key in ('plan', 'contract', 'preflight'))
    for item, label in ((plan, '原生计划'), (contract, '原生执行合同'), (preflight, '原生输入身份')):
        _check_digest(item, label)
    schema = preflight.get('schema', preflight.get('schema_version'))
    supported = {SCHEMAS[namespace]} | ({'robodojo-preflight.v1'} if namespace == 'robodojo' else set())
    if value.get('protocol_id') == 'maniskill-visual-default.v1' and namespace == 'maniskill':
        supported = {'maniskill-visual-preflight.v1'}
    _require(schema in supported, '原生输入身份版本不匹配')
    _require(contract['plan_sha256'] == plan['sha256'] and contract['protocol_sha256'] == plan['protocol']['sha256'],
             '原生合同与计划不匹配')
    _require(len(plan['cases']) == plan['effective_case_denominator'] == plan['requested_cases'] > 0,
             '原生案例分母不匹配')
    ids = [case['case_id'] for case in plan['cases']]
    stream_ids = [stream['stream_id'] for stream in value['streams']]
    _require(len(set(ids)) == len(ids) and len(set(stream_ids)) == len(stream_ids), '原生案例或调用标识重复')
    _require([{k: v for k, v in stream.items() if k != 'stream_id'} for stream in value['streams']] == contract['streams'],
             '原生调用与冻结合同不匹配')
    assigned = [case_id for stream in value['streams'] for case_id in stream['case_ids']]
    _require(Counter(assigned) == Counter(ids), '原生调用未精确覆盖冻结案例')
    _require(all(stream['requested_cases'] == len(stream['case_ids']) for stream in value['streams']), '原生调用分母不匹配')
    return value


def stream_records(db, value, source):
    namespace, _ = SOURCES[source]
    records = {}
    recorded = {row[0] for row in db.execute(
        f'SELECT DISTINCT stream_id FROM {namespace}_stream_runs WHERE execution_id=?', (value['id'],))}
    _require(recorded <= {stream['stream_id'] for stream in value['streams']}, '原生账本包含冻结范围之外的调用')
    for stream in value['streams']:
        history = [dict(row) for row in db.execute(f'''SELECT a.*,r.id IS NOT NULL AS run_exists
            FROM {namespace}_stream_runs a LEFT JOIN runs r ON r.id=a.run_id
            WHERE a.execution_id=? AND a.stream_id=? ORDER BY a.created_at,a.run_id''', (value['id'], stream['stream_id']))]
        for ordinal, attempt in enumerate(history, 1):
            _require(attempt['status'] in STATUSES and bool(attempt['run_deleted']) == (not bool(attempt['run_exists'])),
                     '原生调用状态或运行删除标记不一致')
            attempt.update(ordinal=ordinal, run_deleted=bool(attempt['run_deleted']),
                           run_record_available=bool(attempt.pop('run_exists')), scope='whole_native_invocation')
        latest = history[-1] if history else {}
        result = None
        if latest:
            state = db.execute(f'SELECT * FROM {namespace}_attempt_state WHERE run_id=?', (latest['run_id'],)).fetchone()
            _require(state is not None, '原生调用状态记录缺失')
            result = NativeExecutionService._result(state, value, stream, latest['run_id'])
        unsupported = (value.get('protocol_id') == 'maniskill-visual-default.v1'
                       and stream['task_id'] not in value['preflight']['model']['tasks'])
        if value.get('protocol_id') == 'simpler-visual-matching.v1':
            unsupported = stream['robot'] not in value['preflight']['policy']['robots']
        records[stream['stream_id']] = {'unsupported': unsupported, 'stream': stream, 'history': history, 'latest': latest, 'result': result,
            'cases': {row['case_id']: row for row in result['cases']} if result else {}}
    return records


def case_status(record, case_id, namespace):
    raw = record['cases'].get(case_id)
    if raw is None and record.get('unsupported'):
        return 'BLOCKED', None
    if raw is None:
        return record['latest'].get('status', 'READY'), None
    field = 'success_once' if namespace == 'maniskill' else 'success'
    success = raw.get(field)
    _require(type(success) is bool, '原生案例缺少布尔成功标记：' + field)
    return 'succeeded', success


def progress(counts, successes, size, complete):
    return {'completed_cases': counts['succeeded'], 'finished_cases': sum(counts[key] for key in ('succeeded', 'failed', 'cancelled')),
            'successes': successes, 'denominator': size, 'coverage': counts['succeeded'] / size,
            'success_rate': successes / size if complete else None}


def _summary(value, records, source, active_runs, remote_streams=frozenset()):
    namespace, _ = SOURCES[source]
    counts = dict.fromkeys((*STATUSES, 'READY', 'BLOCKED'), 0)
    successes = 0
    complete = True
    # Records are keyed by stream ID.
    busy = {key for key, record in records.items()
            if record['latest'] and stream_busy(record['latest']['run_id'], key, active_runs, remote_streams)}
    for key, record in records.items():
        latest, result = record['latest'], record['result']
        complete &= bool(latest and latest['status'] == 'succeeded' and not latest['run_deleted']
                         and key not in busy and result and result['status'] == 'completed'
                         and result.get('cleanup_complete') is True)
        for case_id in record['stream']['case_ids']:
            status, success = case_status(record, case_id, namespace)
            # A successful driver without a complete sealed result is corrupt.
            _require(status != 'succeeded' or success is not None, '原生运行完成但缺少案例结果')
            counts[status] += 1
            successes += int(success is True)
    plan = value['plan']
    preflight = value.get('preflight', {})
    identity = serial_identity(namespace, preflight)
    model_ids = identity.get('model_ids') or value.get('model_ids') or [value['model_id']]
    status = ('running' if busy else
              'running' if counts['running'] else 'queued' if counts['queued'] else
              'succeeded' if complete else 'failed' if counts['failed'] else 'cancelled' if counts['cancelled'] else
              'READY' if counts['READY'] == len(plan['cases']) else 'INCOMPLETE')
    summary_progress = progress(counts, successes, len(plan['cases']), complete and value.get('protocol_id') != 'simpler-visual-matching.v1')
    metrics = {}
    if value.get('protocol_id') == 'robodojo-simulation42.v2':
        from local_platform.robodojo.service import default_scores
        rows = [{**r['stream'], 'evaluated_cases': len(r['cases']),
                 'successes': sum(c['success'] for c in r['cases'].values()),
                 'progress_score': r['result']['native_result']['score']}
                for r in records.values()] if complete and plan['classification'] == 'complete' else []
        scores = default_scores({'classification': plan['classification'], 'results_complete': complete, 'streams': rows})
        metrics['scores'] = scores
        summary_progress['success_rate'] = scores['success_rate']['mean'] if scores else None
    return {'id': value['id'], 'created_at': value['created_at'], 'plan_id': value['plan_id'],
            'name': value['name'], 'plan_name': value.get('plan_name', value['plan_id']), 'model_id': ', '.join(model_ids),
            **model_display(namespace, preflight, model_ids, plan['configurations'], identity.get('checkpoint_id')),
            'model_ids': model_ids, **identity, 'source_kind': source, 'status': status, 'protocol': plan['protocol'],
            'classification': plan['classification'], 'capture': True, 'reference_seed': None,
            'denominators': _pick(plan, DENOMINATORS), 'results_complete': complete, 'counts': counts,
            'task_failures': counts['succeeded'] - successes,
            'progress': summary_progress, **metrics}


def _remote_streams(db, source, remote_runs):
    return remote_active_streams(db, SOURCES[source][0], remote_runs)


def choice(row, db, source, active_runs=(), remote_runs=()):
    value = frozen(row, source)
    return _summary(value, stream_records(db, value, source), source, active_runs,
                    _remote_streams(db, source, remote_runs))


def _configuration(config):
    # Checkpoints are comparison subjects. Physical settings and task scope stay
    # in the condition signature, including observation/action dimensions.
    result = {key: val for key, val in config.items() if key not in {'id', 'sha256'} and not key.startswith('checkpoint_')}
    result['groups'] = {key: val for key, val in config.get('groups', {}).items() if key != 'checkpoint'}
    return result


def _media(raw, value, stream, latest, source):
    namespace, http = SOURCES[source]
    camera = raw.get('camera', CAMERAS['simpler']) if namespace == 'simpler' else CAMERAS.get(namespace)
    videos = raw.get('videos', {}) if namespace == 'robodojo' else {camera: raw.get('video')}
    return {camera: {**_pick(ref, ('sha256', 'size_bytes')),
                    'url': f"/api/{http}-executions/{value['id']}/streams/{stream['stream_id']}/attempts/{latest['run_id']}/cases/{raw['case_id']}/videos/{camera}"}
            for camera, ref in videos.items() if ref}


def execution(row, db, source, case_sink=None, active_runs=(), remote_runs=(), *, directory=None, files=None):
    namespace, _ = SOURCES[source]
    value = frozen(row, source)
    plan, preflight = value['plan'], value['preflight']
    records = stream_records(db, value, source)
    public = _summary(value, records, source, active_runs, _remote_streams(db, source, remote_runs))
    issues = []
    missing = [key for key in NATIVE_FIELDS[namespace] if key not in preflight]
    if missing:
        issues.append('冻结原生身份缺项：' + ', '.join(missing))
    matching = value.get('protocol_id') == 'simpler-visual-matching.v1'
    visual = value.get('protocol_id') == 'maniskill-visual-default.v1'
    model_fields = ('model',) if visual else MODEL_FIELDS[namespace]
    missing_models = [key for key in model_fields if key not in preflight]
    if missing_models:
        issues.append('冻结模型身份缺项：' + ', '.join(missing_models))
    model_inputs = _pick(preflight, model_fields)
    checkpoint_ids = [_pick(config, ('checkpoint_id', 'checkpoint_sha256'))
                      for config in plan['configurations'] if 'checkpoint_id' in config]
    if visual:
        checkpoint_ids = [_pick(preflight['model'], ('sha256', 'tasks', 'action_adapter'))]
    elif namespace == 'libero':
        checkpoint_ids = [_pick(preflight.get('admission', {}), ('model_manifest_sha256', 'weights_sha256'))]
    elif namespace == 'robodojo':
        if preflight.get('schema_version', preflight.get('schema')) == 'robodojo-preflight.v2':
            checkpoints = preflight.get('checkpoints', {})
            seeds = {str(case['eval_seed']) for case in plan['cases']}
            if set(checkpoints) != seeds or digest(checkpoints) != preflight.get('checkpoint_sha256'):
                issues.append('逐 seed 检查点身份缺失或与汇总摘要不匹配')
            if value.get('protocol_id') == 'robodojo-simulation42.v2':
                if (preflight.get('model_id') != value['model_id'] or not checkpoints
                        or any(item['model_id'] != value['model_id'] for item in checkpoints.values())
                        or len({item['sha256'] for item in checkpoints.values()}) != 1):
                    issues.append('三个评测种子须共享同一冻结检查点')
            checkpoint_ids = [{"seed": int(seed), **_pick(item, ('model_id', 'sha256', 'train_config_name'))}
                              for seed, item in sorted(checkpoints.items())]
        else:
            checkpoint_ids = [_pick(preflight, ('checkpoint_sha256',))]
    elif namespace in ('robotwin_serial', 'robocasa_serial'):
        checkpoint_ids = [_pick(preflight.get('binding', {}).get('binding', {}),
                                ('checkpoint_manifest_sha256', 'checkpoint_revision', 'source_revision', 'norm_stats_sha256'))]
    native = _pick(preflight, NATIVE_FIELDS[namespace])
    asset_proofs = {}
    if namespace == 'robocasa_serial':
        for record in records.values():
            seed = str(record['stream']['eval_seed'])
            proof = robocasa_asset_proof(preflight, record, directory, files)
            if proof is None:
                issues.append(f'RoboCasa 种子 {seed} 缺少与本次调用及冻结清单匹配的原生资产字节校验证据')
            else:
                asset_proofs[seed] = proof
                # Verification phase is provenance. The physical asset identity still binds every manifest field.
                native['native'][seed]['assets'].pop('assets_verified', None)
        if set(preflight.get('native', {})) != {str(r['stream']['eval_seed']) for r in records.values()}:
            issues.append('RoboCasa 原生资产身份与冻结种子范围不一致')
    if matching:
        native['runtimes'] = {'simpler': preflight['runtimes']['simpler']}
        model_inputs = {**model_inputs, 'runtime': preflight['runtimes']['policy']}
    if namespace == 'libero':
        native['implementation'], policy_files = libero_implementation(preflight)
        model_inputs.update(implementation=policy_files,
                            environments={k: v for k, v in preflight.get('environments', {}).items() if k != 'libero'})
        native['environment'] = preflight.get('environments', {}).get('libero')
        if not native['environment']:
            issues.append('缺少独立LIBERO环境身份')
    inputs_complete = not issues
    conditions = {'protocol': plan['protocol'], 'native_inputs_sha256': digest(native),
                  'metric': 'success_once' if namespace == 'maniskill' else 'success',
                  'metric_scope': 'selected_frozen_cases_not_an_official_combined_score',
                  'retry_rule': value['contract']['retry_rule'],
                  'denominators': _pick(plan, DENOMINATORS)}
    if value.get('protocol_id') == 'robodojo-simulation42.v2':
        conditions['metric_scope'] = 'complete_default_equal_weight_dimensions_and_seeds'
    condition_hashes = _CaseConditions(conditions)
    axes = {key: _AxisValues() for key in CONDITION_AXES}
    configs = {config['id']: _configuration(config) for config in plan['configurations']}
    per_case = {case_id: record for record in records.values() for case_id in record['stream']['case_ids']}
    groups = {'suites': {}, 'tasks': {}}
    cases = []
    for index, case in enumerate(plan['cases']):
        record = per_case[case['case_id']]
        raw = record['cases'].get(case['case_id'])
        latest, stream = record['latest'], record['stream']
        status, success = case_status(record, case['case_id'], namespace)
        case_issues = []
        actual = _pick(raw, ACTUAL_CONDITIONS) if raw else {}
        initial_key = 'native_reset_sha256' if matching else INITIAL_EVIDENCE[namespace]
        initial = raw.get(initial_key) if raw else None
        if initial is None:
            case_issues.append('缺少逐案例初态证据：' + initial_key)
        else:
            _require(_hash(initial) if initial_key.endswith('sha256') else type(initial) is int and initial >= 0,
                     '逐案例初态证据格式无效：' + initial_key)
        if latest.get('run_deleted'):
            case_issues.append('关联原生运行已删除，证据附件不可用')
        scenario = {'task_id': case['task_id'], 'eval_seed': case['eval_seed'],
                    'episode_index': case['episode_index'], 'scenario': case['scenario']}
        settings = {'configuration': configs[case['configuration_id']], 'case': scenario,
                    'invocation_seed': stream['eval_seed'], 'invocation_case_count': stream['requested_cases'],
                    'actual': actual}
        condition_hashes.add(settings)
        for axis, accumulator in axes.items():
            item = settings
            for key in axis.split('.'):
                item = item.get(key) if isinstance(item, dict) else None
            accumulator.add(item)
        result = None
        if raw:
            result = {'execution_status': 'completed', 'success': success, 'metric': conditions['metric'],
                      'episodes': [_pick(raw, ('steps', 'termination', 'native_action_counter', 'native_step_limit'))],
                      'native_metrics': _pick(raw, ('success', 'success_once', 'success_at_end', 'return', 'score')),
                      'actual_conditions': actual, 'videos': _media(raw, value, stream, latest, source),
                      'result_sha256': record['result']['sha256'], 'official_score_available': False}
        item = {**deepcopy(case), 'status': status, 'blockers': [], 'conditions': settings, 'condition_issues': case_issues,
                'attempts': record['history'], 'result': result, 'run_id': latest.get('run_id'),
                'run_deleted': latest.get('run_deleted', False), 'run_record_available': latest.get('run_record_available', False),
                'error': latest.get('error'), 'stream_id': stream['stream_id']}
        if record['unsupported']:
            item['blockers'] = [{'code': 'model_unsupported', 'detail': '模型不支持此任务'}]
        issues.extend(issue for issue in case_issues if issue not in issues)
        suite = case['groups']['robot'] if matching else case['groups'].get('suite', 'ungrouped')
        for kind, group_id in (('suites', suite), ('tasks', case['task_id'])):
            group = groups[kind].setdefault(group_id, {'counts': dict.fromkeys(public['counts'], 0), 'successes': 0, 'complete': True})
            if matching and kind == 'tasks':
                group['robot'] = suite
            group['counts'][status] += 1
            group['successes'] += int(success is True)
            group['complete'] &= bool(record['result'] and record['result']['status'] == 'completed'
                                      and latest.get('status') == 'succeeded' and latest.get('run_id') not in active_runs
                                      and not latest.get('run_deleted') and record['result'].get('cleanup_complete') is True)
        if case_sink is None:
            cases.append(item)
        else:
            try:
                case_sink(value['id'], index, item)
            except Exception as error:
                raise _CaseSinkError() from error
    conditions['cases'], identity = condition_hashes.finish()
    public.update(binding_sha256=row['sha256'], comparison_scope='native_frozen_invocations',
                  conditions_sha256=identity, conditions_complete=not issues, condition_issues=issues,
                  model_identity={'model_ids': public['model_ids'], 'inputs_sha256': digest(model_inputs),
                                  'checkpoints': checkpoint_ids, 'preflight_sha256': preflight['sha256'],
                                  **({'policy_implementation': policy_files} if namespace == 'libero' else {})},
                  runtime_identity={'sha256': conditions['native_inputs_sha256'],
                                    'inputs_complete': inputs_complete,
                                    'components': {key: digest(val) for key, val in native.items()},
                                    **({'asset_proofs': asset_proofs} if namespace == 'robocasa_serial' else {})},
                  implementation_sha256=digest(preflight.get('implementation', {})),
                  primary_metric=conditions['metric'], official_benchmark_score=False, official_score_available=False,
                  reference_pipeline_conformance='NOT_VERIFIED',
                  **({'cases': cases} if case_sink is None else {'case_count': len(plan['cases'])}))
    public['group_summaries'] = {kind: [
        {'id': group_id, **_pick(g, ('robot',)), 'counts': g['counts'], 'task_failures': g['counts']['succeeded'] - g['successes'],
         'progress': progress(g['counts'], g['successes'], sum(g['counts'].values()), g['complete'])}
        for group_id, g in entries.items()] for kind, entries in groups.items()}
    return public, conditions, {axis: accumulator.finish() for axis, accumulator in axes.items()}
