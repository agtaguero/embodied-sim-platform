"""Frozen inputs and configuration for the complete LIBERO metric module."""
from pathlib import Path
from types import SimpleNamespace as NS

from ..runners import libero

SCHEMA = 'libero-native-sequence.v1'


def checkpoint_suites(key):
    if key in {'oft-libero10', 'groot17-libero10'}:
        return ['libero_10']
    if key == 'pi05-libero':
        return ['libero_10', 'libero_90', 'libero_goal', 'libero_object', 'libero_spatial']
    raise ValueError('Unregistered native LIBERO checkpoint')


def validate_checkpoint_tasks(key, task_ids):
    allowed = checkpoint_suites(key)
    if any(libero.resolve_task(task)['suite'] not in allowed for task in task_ids):
        raise ValueError('This checkpoint is registered only for LIBERO-10 tasks')


def validate_configuration(config):
    keys = {'schema', 'inputs', 'seed', 'episodes_per_task', 'episodes', 'max_steps',
            'use_mp', 'num_procs', 'capture_video', 'run_id'}
    if not isinstance(config, dict) or set(config) != keys or config['schema'] != SCHEMA:
        raise ValueError('Unsupported LIBERO native sequence configuration')
    for key, low, high in (('seed', 0, 2**31 - 1), ('episodes_per_task', 1, 10000),
                           ('episodes', 1, 100000), ('max_steps', 1, 20000), ('num_procs', 1, 20)):
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError(f'Invalid LIBERO {key}')
    if type(config['use_mp']) is not bool or type(config['capture_video']) is not bool:
        raise ValueError('LIBERO parallelism and recording must be explicit booleans')
    if not isinstance(config['run_id'], str) or not 1 <= len(config['run_id']) <= 240:
        raise ValueError('LIBERO invocation requires a bounded run ID')
    inputs = config['inputs']
    if not isinstance(inputs, dict) or set(inputs) != {'source', 'tasks'}:
        raise ValueError('LIBERO invocation requires frozen native inputs')
    tasks = inputs['tasks']
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 130:
        raise ValueError('LIBERO invocation requires a nonempty bounded task sequence')
    task_ids = []
    for task in tasks:
        if (not isinstance(task, dict) or set(task) != {'task_id', 'language'}
                or not isinstance(task['language'], str) or not task['language'].strip()
                or len(task['language']) > 4096):
            raise ValueError('LIBERO task requires its frozen native language')
        libero.resolve_task(task['task_id'])
        task_ids.append(task['task_id'])
    if len(set(task_ids)) != len(tasks) or config['episodes'] != len(tasks) * config['episodes_per_task']:
        raise ValueError('LIBERO task sequence or total episode count is inconsistent')


def _tasks(identity, task_ids):
    from libero.libero import benchmark
    rows, selections = [], []
    for task_id in task_ids:
        entry = libero.resolve_task(task_id)
        suite, index, task = libero.native_task(benchmark, entry)
        libero.task_files(identity, suite, index, entry)
        rows.append({'task_id': task_id, 'language': task.language})
        if not selections or selections[-1]['suite'] != entry['suite']:
            selections.append({'suite': entry['suite'], 'benchmark': suite, 'task_ids': [], 'task_keys': {}})
        selections[-1]['task_ids'].append(index)
        selections[-1]['task_keys'][index] = task_id
    return rows, selections


def inspect_inputs(task_ids, workspace):
    """Run in the dedicated LIBERO interpreter, without constructing environments."""
    identity = libero.source_identity()
    libero._configure_source(Path(workspace), identity['source_path'])
    from ..protocol_execution.reference import load_metric
    load_metric(identity['source_path'])  # Verify complete native imports and pinned files.
    rows, _ = _tasks(identity, task_ids)
    return {'source': identity, 'tasks': rows}


def prepare(config, output):
    validate_configuration(config)
    identity = libero.source_identity()
    if identity != config['inputs']['source']:
        raise ValueError('Native LIBERO source or assets differ from the frozen invocation')
    libero._configure_source(Path(output), identity['source_path'])
    from ..protocol_execution.reference import load_metric
    metric = load_metric(identity['source_path'])
    rows, selections = _tasks(identity, [row['task_id'] for row in config['inputs']['tasks']])
    if rows != config['inputs']['tasks']:
        raise ValueError('Native LIBERO language differs from the frozen tasks')
    modalities = {'rgb': ['agentview_rgb', 'eye_in_hand_rgb'],
                  'low_dim': ['gripper_states', 'joint_states', 'eef_pos', 'eef_quat']}
    metric.ObsUtils.initialize_obs_utils_with_obs_specs({'obs': modalities})
    for selection in selections:
        suite = selection['benchmark']
        # VLA language comes from the frozen task text, not an embedding model.
        # Original ObsUtils still prepares task_emb; MetricAlgorithm never feeds
        # this placeholder to the checkpoint.
        suite.set_task_embs(metric.torch.zeros((suite.n_tasks, 1)))
    package = Path(identity['source_path']) / 'libero/libero'
    cfg = NS(lifelong=NS(algo='Multitask'), device='cpu',
             eval=NS(n_eval=config['episodes_per_task'], max_steps=config['max_steps'],
                     use_mp=config['use_mp'], num_procs=config['num_procs']),
             data=NS(img_h=128, img_w=128, obs=NS(modality=modalities), obs_key_mapping={
                 'agentview_rgb': 'agentview_image', 'eye_in_hand_rgb': 'robot0_eye_in_hand_image',
                 'gripper_states': 'robot0_gripper_qpos', 'joint_states': 'robot0_joint_pos',
                 'eef_pos': 'robot0_eef_pos', 'eef_quat': 'robot0_eef_quat'}),
             bddl_folder=str(package / 'bddl_files'), init_states_folder=str(package / 'init_files'))
    return cfg, selections
