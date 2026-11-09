"""Freeze complete native task sequences with common per-seed settings."""
from ..evaluation_protocols import digest, get_protocol, verify_plan

PROTOCOL_ID = 'libero-benchmark-default.v2'
PROFILE = 'libero-native-sequence.v1'
RETRY = 'restart_all_selected_tasks_from_original_seed_with_fresh_policy'


def execution_contract(plan):
    verify_plan(plan)
    if plan['protocol']['id'] != PROTOCOL_ID:
        raise ValueError('The original LIBERO sequence requires a new v2 benchmark plan')
    protocol = get_protocol(PROTOCOL_ID)
    reference = {row['id']: {**protocol['defaults'], **row} for row in protocol['configurations']}
    configurations = plan['configurations']
    selected = {row['id'] for row in configurations}
    if [row['id'] for row in configurations] != [row['id'] for row in protocol['configurations'] if row['id'] in selected]:
        raise ValueError('LIBERO task sequence must preserve the frozen native catalog order')
    common = {key: configurations[0][key] for key in protocol['allowed_overrides']}
    for config in configurations:
        if any(config[key] != value for key, value in common.items()):
            raise ValueError('Original LIBERO task sequence requires common evaluation settings')
        for key, value in reference[config['id']].items():
            if key not in common and config.get(key) != value:
                raise ValueError('Unsupported native LIBERO condition change: ' + key)
        if config['initial_state_indices'] != list(range(config['episodes'])):
            raise ValueError('Original LIBERO metric requires the ordered initial-state prefix')
    streams = []
    for seed in common['eval_seeds']:
        case_ids = []
        for config in configurations:
            cases = [row for row in plan['cases'] if row['configuration_id'] == config['id'] and row['eval_seed'] == seed]
            if [row['scenario']['init_state_index'] for row in cases] != list(range(common['episodes'])):
                raise ValueError('Native LIBERO cases must cover the exact ordered state prefix')
            if any(reason['code'] == 'missing_dependency' for row in cases for reason in row['blockers']):
                raise ValueError('Explicit dependency blockers prevent native LIBERO execution')
            case_ids.extend(row['case_id'] for row in cases)
        streams.append({'configuration_id': 'selected-task-sequence', 'eval_seed': seed,
                        'task_ids': [row['task_id'] for row in configurations],
                        'episodes_per_task': common['episodes'], 'max_steps': common['max_steps'],
                        'use_mp': common['use_mp'], 'num_procs': common['num_procs'],
                        'requested_cases': len(case_ids), 'native_cases': 20 * len(configurations), 'case_ids': case_ids})
    result = {'schema': 'libero-native-sequence-contract.v1', 'protocol_id': PROTOCOL_ID,
              'protocol_sha256': protocol['sha256'], 'plan_sha256': plan['sha256'], 'streams': streams,
              'retry_rule': RETRY, 'official_score_available': False}
    return {**result, 'sha256': digest(result)}
