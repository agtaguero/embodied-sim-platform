"""Freeze independently seeded suites with serial tasks and episodes."""
from ..evaluation_protocols import digest, get_protocol, verify_plan

PROTOCOL_ID = 'libero-vla-default.v1'
PROFILE = 'libero-vla-suite.v1'
RETRY = 'restart_selected_suite_from_first_task_with_fresh_policy'


def execution_contract(plan):
    verify_plan(plan)
    if plan['protocol']['id'] != PROTOCOL_ID:
        raise ValueError('LIBERO requires a new 40x50 VLA default plan')
    protocol = get_protocol(PROTOCOL_ID)
    reference = {row['id']: {**protocol['defaults'], **row} for row in protocol['configurations']}
    configurations = plan['configurations']
    selected = {row['id'] for row in configurations}
    if [row['id'] for row in configurations] != [row['id'] for row in protocol['configurations'] if row['id'] in selected]:
        raise ValueError('LIBERO task sequence must preserve the frozen catalog order')
    for config in configurations:
        for key, value in reference[config['id']].items():
            if key not in protocol['allowed_overrides'] and config.get(key) != value:
                raise ValueError('Unsupported LIBERO condition change: ' + key)
        if config['initial_state_indices'] != list(range(config['episodes'])):
            raise ValueError('LIBERO requires the ordered initial-state prefix')
    streams = []
    for suite in dict.fromkeys(row['groups']['suite'] for row in configurations):
        tasks = [row for row in configurations if row['groups']['suite'] == suite]
        first = tasks[0]
        if any(any(row[key] != first[key] for key in protocol['allowed_overrides']) for row in tasks):
            raise ValueError('A LIBERO suite requires common evaluation settings')
        for seed in first['eval_seeds']:
            case_ids = []
            for config in tasks:
                cases = [row for row in plan['cases'] if row['configuration_id'] == config['id'] and row['eval_seed'] == seed]
                if [row['scenario']['init_state_index'] for row in cases] != list(range(first['episodes'])):
                    raise ValueError('LIBERO cases must cover the exact ordered state prefix')
                if any(reason['code'] == 'missing_dependency' for row in cases for reason in row['blockers']):
                    raise ValueError('Explicit dependency blockers prevent LIBERO execution')
                case_ids.extend(row['case_id'] for row in cases)
            streams.append({'configuration_id': suite, 'suite': suite, 'eval_seed': seed,
                            'environment_seed': first['environment_seed'],
                            'task_ids': [row['task_id'] for row in tasks],
                            'episodes_per_task': first['episodes'], 'max_steps': first['max_steps'],
                            'requested_cases': len(case_ids), 'native_cases': 50 * len(tasks), 'case_ids': case_ids})
    result = {'schema': 'libero-vla-suite-contract.v1', 'protocol_id': PROTOCOL_ID,
              'protocol_sha256': protocol['sha256'], 'plan_sha256': plan['sha256'], 'streams': streams,
              'retry_rule': RETRY, 'official_score_available': False}
    return {**result, 'sha256': digest(result)}
