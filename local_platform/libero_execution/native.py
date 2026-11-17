"""Frozen source, tasks and configuration for a serial LIBERO VLA suite."""
from pathlib import Path

from ..runners import libero

SCHEMA = 'libero-vla-suite.v1'
SUITE_LIMITS = {'libero_spatial': 220, 'libero_object': 280, 'libero_goal': 300, 'libero_10': 520}


def checkpoint_suites(key):
    if key in {'oft-libero10', 'groot17-libero10'}:
        return ['libero_10']
    if key == 'pi05-libero':
        return list(SUITE_LIMITS)
    raise ValueError('Unregistered native LIBERO checkpoint')


def validate_checkpoint_tasks(key, task_ids):
    allowed = checkpoint_suites(key)
    if any(libero.resolve_task(task)['suite'] not in allowed for task in task_ids):
        raise ValueError('This checkpoint is registered only for LIBERO-10 tasks or supported default suites')


def validate_configuration(config):
    keys = {'schema', 'inputs', 'seed', 'environment_seed', 'episodes_per_task', 'episodes', 'max_steps',
            'capture_video', 'run_id'}
    if not isinstance(config, dict) or set(config) != keys or config['schema'] != SCHEMA:
        raise ValueError('Unsupported LIBERO VLA suite configuration')
    for key, low, high in (('seed', 0, 2**31 - 1), ('episodes_per_task', 1, 50),
                           ('episodes', 1, 500), ('max_steps', 1, 20000), ('environment_seed', 0, 0)):
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError(f'Invalid LIBERO {key}')
    if type(config['capture_video']) is not bool:
        raise ValueError('LIBERO recording must be an explicit boolean')
    if not isinstance(config['run_id'], str) or not 1 <= len(config['run_id']) <= 240:
        raise ValueError('LIBERO invocation requires a bounded run ID')
    inputs = config['inputs']
    if not isinstance(inputs, dict) or set(inputs) != {'source', 'tasks'}:
        raise ValueError('LIBERO invocation requires frozen native inputs')
    tasks = inputs['tasks']
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 10:
        raise ValueError('LIBERO invocation requires one nonempty suite')
    entries = []
    for task in tasks:
        if (not isinstance(task, dict) or set(task) != {'task_id', 'language'}
                or not isinstance(task['language'], str) or not task['language'].strip()
                or len(task['language']) > 4096):
            raise ValueError('LIBERO task requires its frozen native language')
        entries.append(libero.resolve_task(task['task_id']))
    suites = {entry['suite'] for entry in entries}
    indices = [entry['native_index'] for entry in entries]
    if (len(suites) != 1 or not suites <= set(SUITE_LIMITS) or indices != sorted(set(indices))
            or config['episodes'] != len(tasks) * config['episodes_per_task']):
        raise ValueError('LIBERO suite, task order or total episode count is inconsistent')


def _tasks(identity, task_ids, *, states=False):
    from libero.libero import benchmark
    rows, prepared = [], []
    for task_id in task_ids:
        entry = libero.resolve_task(task_id)
        suite, index, task = libero.native_task(benchmark, entry)
        bddl, _ = libero.task_files(identity, suite, index, entry)
        rows.append({'task_id': task_id, 'language': task.language})
        if states:
            prepared.append({'entry': entry, 'bddl': str(bddl),
                             'states': libero.reference_states(suite, index, entry)})
    return rows, prepared


def inspect_inputs(task_ids, workspace):
    """Run in the dedicated interpreter without constructing environments."""
    identity = libero.source_identity()
    libero._configure_source(Path(workspace), identity['source_path'])
    rows, _ = _tasks(identity, task_ids)
    return {'source': identity, 'tasks': rows}


def prepare(config, output):
    validate_configuration(config)
    identity = libero.source_identity()
    if identity != config['inputs']['source']:
        raise ValueError('Native LIBERO source or assets differ from the frozen invocation')
    libero._configure_source(Path(output), identity['source_path'])
    rows, tasks = _tasks(identity, [row['task_id'] for row in config['inputs']['tasks']], states=True)
    if rows != config['inputs']['tasks']:
        raise ValueError('Native LIBERO language differs from the frozen tasks')
    return tasks
