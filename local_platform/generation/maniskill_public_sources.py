"""Released ManiSkill trajectories and the official IL replay presets."""
import hashlib
import json
from pathlib import Path

from local_platform.data_assets.source_integrity import checked_file
from .maniskill_shared.replay_assets import tree_identity

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / 'config/generation/maniskill-public-replays.json'
PROVIDER = 'maniskill_public_replay'


def bindings():
    return json.loads(REGISTRY.read_text())['sources']


def recipes():
    for source in bindings():
        for preset in source['presets']:
            conversion = preset['kind'] == 'il'
            mode = preset['control_mode']
            observation = preset['obs_mode']
            name = f"{source['task_id']} · {source['demonstration_type']} · {mode} · {observation}"
            recipe = dict(id=preset['id'], name=name, benchmark_id='maniskill', task_id=source['task_id'],
                          backend_id='sapien', method='SOURCE_REPLAY', provider=PROVIDER, release='1.0.0',
                          robot_id=source['robot_id'], control_mode=mode, sampling_preset='fixed_source_episode',
                          official_source_id=source['id'], replay_preset=preset,
                          description=('官方模仿学习示范转换，保留指定观察模式和动作空间。' if conversion
                                       else '官方源示范动作回放，使用公开初态、成功筛选和原生记录器。'))
            yield recipe, ('maniskill_ppo_ee' if 'ee_delta' in mode else 'maniskill_replay')


def source_identity(source_id, runtime_root, *, fresh=False):
    source = next((row for row in bindings() if row['id'] == source_id), None)
    if source is None:
        raise ValueError(f'Unregistered public source {source_id}')
    directory = Path(runtime_root).resolve() / '.local-data/source-replay' / source_id
    if directory.resolve() != directory:
        raise ValueError('Public trajectory directory contains symbolic links')
    files = {key: checked_file(directory / key, binding, fresh=fresh) for key, binding in source['files'].items()}
    metadata = json.loads((directory / 'trajectory.json').read_text())
    if metadata['env_info']['env_id'] != source['task_id']:
        raise ValueError('Published source task differs from binding')
    episodes = []
    for original in metadata['episodes']:
        if original['control_mode'] != source['control_mode']:
            raise ValueError('Published controller differs from binding')
        episodes.append(dict(key='traj_'+str(original['episode_id']), seed=original['episode_seed'],
                             steps=original['elapsed_steps'], source_success=original.get('success')))
    if not episodes or len({e['key'] for e in episodes}) != len(episodes):
        raise ValueError('Expected a nonempty unique official episode index')
    definition = {k: v for k, v in source.items() if k != 'presets'}
    return dict(directory=str(directory), files=files, source=definition, episodes=episodes,
                source_metadata={k: v for k, v in metadata.items() if k != 'episodes'},
                manifest_sha256=files['trajectory.json']['sha256'])


def runtime_assets(package_asset_root, *, fresh=False):
    package = Path(package_asset_root).resolve().parent
    directories = ['trajectory', 'agents', 'envs', 'utils', 'sensors', 'assets/robots/panda']
    digests = {}
    for name in directories:
        files = tree_identity(package / name, fresh=fresh)
        digests[name] = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return dict(package_root=str(package), tree_sha256=digests)
