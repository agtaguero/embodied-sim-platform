"""Rebuild the benchmark catalog from the pinned, installed ManiSkill registry.

Run with .runtimes/envs/maniskill/bin/python config/runtime-specs/maniskill/generate_catalog.py.
No native environment is created and no task assets are downloaded.
"""
import hashlib
import importlib.metadata
import inspect
import json
import os
from pathlib import Path
import re

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / ".sim-platform-root").is_file())
os.environ.setdefault('MS_ASSET_DIR', str(ROOT / '.runtimes/assets/maniskill'))
os.environ.setdefault('MPLCONFIGDIR', str(ROOT / '.cache/matplotlib'))

import mani_skill
from mani_skill.agents.base_agent import BaseAgent
from mani_skill.utils.registration import REGISTERED_ENVS
from mani_skill.agents.registration import REGISTERED_AGENTS
from mani_skill.utils.assets import DATA_SOURCES, DATA_GROUPS, expand_data_group_into_individual_data_source_ids

if importlib.metadata.version('mani-skill') != '3.0.1':
    raise RuntimeError('Catalog regeneration requires the pinned ManiSkill 3.0.1 runtime')
assets_root = Path(os.environ['MS_ASSET_DIR'])
tasks, excluded = [], []

def dependencies(ids):
    expanded = set()
    for key in ids:
        expanded.update(expand_data_group_into_individual_data_source_ids(key) if key in DATA_GROUPS else [key])
    result = []
    for key in sorted(expanded):
        data = DATA_SOURCES[key]
        path = Path(data.output_dir) / data.target_path
        result.append({'id':key, 'path':str(path.relative_to(assets_root)), 'url':data.url or f'https://huggingface.co/datasets/{data.hf_repo_id}', 'sha256':data.checksum})
    return result

def robot_for(uid, cls):
    if uid.startswith('RotateValve'): return 'dclaw', True
    if uid.startswith('RotateSingleObject'): return 'allegro_hand_right_touch', True
    if uid == 'PickCubeSO100-v1': return 'so100', True
    if uid == 'PickCubeWidowXAI-v1': return 'widowxai', True
    if 'bridge_dataset_eval' in cls.__module__:
        return 'widowx250s_bridgedataset_' + ('sink' if cls.scene_setting == 'sink' else 'flat_table'), True
    if uid in ('UnitreeG1PlaceAppleInBowl-v1','UnitreeG1TransportBox-v1'):
        return 'unitree_g1_simplified_upper_body_with_head_camera', True
    for base in cls.__mro__:
        default = inspect.signature(base.__init__).parameters.get('robot_uids')
        if default and default.default is not inspect.Parameter.empty:
            return default.default, False
    raise ValueError(uid)

for uid, spec in REGISTERED_ENVS.items():
    if uid == 'Empty-v1':
        excluded.append({'native_id':uid, 'reason':'Empty testing environment without a task objective.'})
        continue
    if 'SceneManipulation' in uid or uid in ('RoboCasaKitchen-v1','TableTopFreeDraw-v1'):
        excluded.append({'native_id':uid, 'reason':'Exploration/scene template without benchmark success metrics; not an evaluable task.'})
        continue
    cls = spec.cls
    module = cls.__module__
    suite = module.split('.tasks.',1)[1].split('.')[0]
    if suite == 'rotate_cube': suite = 'dexterity'
    robot, fixed = robot_for(uid, cls)
    if inspect.isclass(robot):
        # Official control tasks pass bundled agent classes, not registry IDs.
        # Keep the native constructor default rather than forwarding its label.
        if not issubclass(robot, BaseAgent):
            raise ValueError(f'{uid}: unsupported native robot class')
        mjcf = Path(robot.mjcf_path).resolve(strict=True)
        mjcf.relative_to(Path(mani_skill.__file__).parent.resolve())
        robot, fixed = robot.uid, True
        supported, robot_assets = [robot], {robot: []}
    else:
        supported = getattr(cls,'SUPPORTED_ROBOTS',None) or [robot]
        if fixed: supported = [robot]
        robot_assets = {}
        for group in supported:
            ids = [group] if isinstance(group,str) else list(group)
            for robot_id in ids:
                robot_assets[robot_id] = dependencies(REGISTERED_AGENTS[robot_id].asset_download_ids)
    default_ids = [robot] if isinstance(robot,str) else list(robot)
    required = dependencies(spec.asset_download_ids)
    # The upstream Door registration omits its inherited asset dependency.
    if uid == 'OpenCabinetDoor-v1': required = dependencies(['partnet_mobility_cabinet'])
    task_assets = list(required)
    for robot_id in default_ids:
        for asset in robot_assets[robot_id]:
            if asset not in required: required.append(asset)
    obs = list(cls.SUPPORTED_OBS_MODES)
    rewards = list(cls.SUPPORTED_REWARD_MODES)
    default_reward = rewards[0]
    doc = inspect.getdoc(cls) or ''
    description = re.sub(r'\s+',' ', doc.split('**Randomizations:**')[0].replace('**Task Description:**','')).strip()
    source_file = Path(inspect.getfile(cls))
    relative_source = source_file.relative_to(Path(mani_skill.__file__).parent.parent)
    tasks.append({
        'id':uid,'name':re.sub(r'(?<=[a-z])(?=[A-Z])',' ',uid.removesuffix('-v1')), 'native_id':uid, 'suite':suite,
        'max_episode_steps':spec.max_episode_steps, 'supported_robots':supported,
        'default_robot':robot,'fixed_robot':fixed,'supported_observation_modes':obs,'default_observation_mode':'state' if 'state' in obs else obs[0],
        'supported_reward_modes':rewards,'default_reward_mode':default_reward,
        'requires_cuda_observations':obs[0] not in ('state','state_dict','none'),
        # Cartpole builds a RenderMaterial even for state-only CPU execution.
        'requires_renderer':suite == 'drawing' or uid in ('PushT-v1', 'MS-CartpoleBalance-v1', 'MS-CartpoleSwingUp-v1') or obs[0] not in ('state','state_dict','none'),
        'asset_download_ids': sorted(set([x['id'] for x in required])), 'task_assets':task_assets, 'required_assets':required,'robot_assets':robot_assets,
        'required_packages':['svgpathtools'] if uid == 'DrawSVG-v1' else [],
        'description':description,
        'task_card_url':f'https://github.com/mani-skill/ManiSkill/blob/v3.0.1/{relative_source}',
        'source_sha256':hashlib.sha256(source_file.read_bytes()).hexdigest(),
    })

data = {'benchmark_id':'maniskill','source':{'repository':'https://github.com/mani-skill/ManiSkill','version':'3.0.1','revision':'v3.0.1','registry':'mani_skill.utils.registration.REGISTERED_ENVS','official_registry_count':len(REGISTERED_ENVS),'documentation':'https://maniskill.readthedocs.io/en/latest/tasks/index.html'},
        'scope':'All evaluable rigid-body tasks registered by ManiSkill 3.0.1, including return-based control tasks. Only empty environments and scene templates without task objectives are excluded.',
        'unsupported_scope':[{'id':'maniskill2_soft_body','reason':'ManiSkill 2 soft-body tasks are not integrated into ManiSkill 3.0.1 and require a separate runtime/adapter.'}],
        'tasks':sorted(tasks,key=lambda t:(t['suite'],t['id'])), 'excluded_tasks':excluded}
(ROOT / 'config/runtime-specs/maniskill/tasks.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
print('catalog:',len(tasks),'tasks;',len(excluded),'excluded')
