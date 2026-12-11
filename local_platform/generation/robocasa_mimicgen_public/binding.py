"""Freeze a released-order source pool independently of the qualified ten-demo recipes."""
from pathlib import Path

from local_platform import robocasa_assets
from local_platform.data_assets.dataset import read_json
from local_platform.data_assets.source_integrity import checked_file, file_hash
from local_platform.native.content import digest, safe_path
from .. import robocasa_registry_sources, robocasa_sources, software_egl
from ..robocasa_mimicgen_runtime import DEFINITION as SINK
from ..robocasa_mimicgen_tasks_source import load_task_definition
from ..robocasa_shared.source_repositories import frozen_sources

PROVIDER = 'robocasa_mimicgen_public'
MAX_SOURCES = 100


def recipe_binding(task_id):
    return dict(id=f'robocasa.{task_id}.mimicgen.public.v1', provider=PROVIDER,
                task_id=task_id, benchmark_id='robocasa', method='DEMO_AUGMENT',
                source_kind='official', backend_id='mujoco', robot_id='PandaOmron',
                control_mode='HYBRID_MOBILE_BASE_OSC_POSE')


def task_settings(task_id):
    if task_id == 'PickPlaceCounterToSink':
        task = read_json(SINK)
        return robocasa_sources.definition(task['source_id']), task
    if task_id in ('OpenDrawer', 'CloseDrawer'):
        shared = read_json(SINK.with_name('robocasa-mimicgen-drawers.json'))
        task = shared['tasks'][task_id]
        return robocasa_registry_sources.definition(task['source_id']), {**shared, **task}
    value = load_task_definition(task_id)
    return value['source'], value['runtime']


def limit_path(root, task_id):
    return safe_path(root / '.local-data/generation-inputs', f'robocasa-mimicgen-public/{task_id}/limit.json')


def check_limit(value):
    if type(value) is not int or not 5 <= value <= MAX_SOURCES:
        raise ValueError('Public MimicGen source limit must be an integer from 5 to 100')
    return value


def payload_paths(key):
    return (f'data/chunk-000/{key}.parquet', f'extras/{key}/states.npz',
            f'extras/{key}/model.xml.gz', f'extras/{key}/ep_meta.json')


def released_pool(root, task_id, source, *, fresh=False):
    if source['task_id'] != task_id:
        raise ValueError('MimicGen source belongs to a different task')
    setting = limit_path(root, task_id)
    limit = check_limit(read_json(setting)['source_limit'] if setting.exists() else MAX_SOURCES)
    directory = safe_path(root / '.local-data/source-replay', source['id'])
    manifest = read_json(safe_path(directory, 'manifest.json'))
    index = manifest['index']
    if (manifest['source'] != source or digest(index) != source['source_index_sha256']
            or len(index['episodes']) != source['episode_count']):
        raise ValueError('Released MimicGen source index differs')
    selected = index['episodes'][:limit]
    files = {v['path']: v for v in index['files']}
    data = directory / 'data'
    names = ['extras/dataset_meta.json', 'meta/modality.json', 'meta/info.json']
    rows = []
    for i, entry in enumerate(selected):
        key = f'episode_{i:06d}'
        if entry['key'] != key:
            raise ValueError('Released source index order differs')
        names.extend(payload_paths(key))
        rows.append(dict(hdf5_demo=f'demo_{i}', source_episode=key, samples=entry['steps'],
                         state_width=entry['state_width']))
    for name in names:
        checked_file(safe_path(data, name), files[name], fresh=fresh)
    selection = dict(ordering='retained LeRobot episode index', n=len(rows), limit=limit, filter_key=None)
    adapted = dict(selection=selection, selected_episodes=rows,
                   source_pool_sha256=digest(dict(index=source['source_index_sha256'], selection=selection, rows=rows)))
    return dict(official_source=dict(source=source, directory=str(directory)), mimicgen_input=adapted)


def execution_binding(runtime_root, task_id, *, fresh=False):
    root = Path(runtime_root).resolve()
    source, task = task_settings(task_id)
    pool = released_pool(root, task_id, source, fresh=fresh)
    repositories = frozen_sources(root, task['sources'])
    template = safe_path(Path(repositories['mimicgen']['path']), task['template'])
    template_sha = file_hash(template)
    if task.get('template_sha256', template_sha) != template_sha:
        raise ValueError('Official template digest differs')
    compat = task['pretrain_compat']
    compat_path = safe_path(Path(repositories['robocasa']['path']), compat['source'])
    if file_hash(compat_path) != compat['sha256']:
        raise ValueError('Official pretrain configuration differs')
    runtime = dict(sources=repositories, template=dict(path=str(template), sha256=template_sha),
                   pretrain_compat=dict(path=str(compat_path), kwargs=compat['kwargs'], sha256=compat['sha256']),
                   interface_name=task['prepared']['interface_name'],
                   expected_gripper=task.get('resolved_gripper_binding'),
                   assets=robocasa_assets.identity(root, expected_manifest_sha256=task['assets_manifest_sha256'],
                                                   fresh=True, portable=True))
    return dict(**pool, mimicgen_runtime=runtime, software_renderer=software_egl.identity(fresh=fresh))
