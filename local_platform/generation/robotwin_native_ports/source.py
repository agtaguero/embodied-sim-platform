"""Finite, verified native Aloha demonstrations for original-asset replay."""
from __future__ import annotations

import numpy as np

from ..dataset import read_episode, read_manifest
from ..native_augmentation import validate_source_manifest

REVISION = 'ea8b21121ebb3cd201ff5b3fe361944ac94eda3f'
FIELDS = ('joint_drive_position', 'joint_drive_velocity', 'feedforward_force')
JOINTS = ['right_wheel', 'left_wheel', 'fl_castor_wheel', 'fr_castor_wheel',
          'rr_castor_wheel', 'rl_castor_wheel']
JOINTS += [f'{side}_joint1' for side in ('fl', 'fr', 'lr', 'rr')]
JOINTS += ['fl_wheel', 'fr_wheel', 'rr_wheel', 'rl_wheel']
JOINTS += [f'{side}_joint{i}' for i in range(2, 7) for side in ('fl', 'fr', 'lr', 'rr')]
JOINTS += ['fl_joint7', 'fl_joint8', 'fr_joint7', 'fr_joint8']


def source_reasons(recipe, metadata, arrays):
    reasons = []
    profile, provenance = metadata.get('profile', {}), metadata.get('provenance', {})
    if (metadata.get('task_id') != 'stack_blocks_two' or recipe.get('task_id') != 'stack_blocks_two'
            or provenance.get('provider') != 'robotwin_native_augmentation'
            or provenance.get('sampling_preset') != 'clean'
            or provenance.get('source', {}).get('revision') != REVISION):
        reasons.append('原版资产重放要求固定版本 stack_blocks_two clean 原生扩增源')
    binding = ('robotwin', 'sapien', 'aloha-agilex', 'native_dense_joint_position_velocity')
    if tuple(profile.get(k) for k in ('benchmark_id', 'backend_id', 'robot_id', 'control_mode')) != binding:
        reasons.append('源示范不是已注册的原生 Aloha 驱动绑定')
    order = ['entity0:' + name for name in JOINTS]
    if profile.get('joint_order') != order:
        reasons.append('源示范全部 38 关节顺序发生变化')
    drives = profile.get('native_drive_properties')
    if (not isinstance(drives, list) or len(drives) != 38
            or any(not isinstance(d, dict) or d.get('joint') != name or d.get('stiffness') != 1000
                   or d.get('damping') != 200 or d.get('mode') != 'force'
                   or d.get('force_limit') != float(np.finfo(np.float32).max)
                   for name, d in zip(order, drives))):
        reasons.append('源示范实际 38 关节驱动增益/力限幅与原生固定绑定不同')
    if profile.get('semantic_actors') != {'block1': 0, 'block2': 1}:
        reasons.append('源示范缺少两个积木的显式语义绑定')
    t = metadata.get('T', 0)
    shapes = {'obs__joint_position': (t+1, 38), 'obs__joint_velocity': (t+1, 38),
              'state__robot_base_pose_wxyz': (t+1, 1, 7),
              'state__object_pose_world_wxyz': (t+1, 2, 7),
              'state__object_velocity_world': (t+1, 2, 6),
              'command__valid_substeps': (t, 15), 'command__gripper_normalized': (t, 15, 2)}
    for field in FIELDS:
        shapes['command__' + field] = (t, 15, 38)
        command = profile.get('command_fields', {}).get(field, {})
        if command.get('joint_order') != order or command.get('chunk_shape') != [15, 38]:
            reasons.append('源示范驱动字段没有显式完整关节和子步语义：' + field)
        mode = 'native_feedforward_force' if field == 'feedforward_force' else 'absolute_native_drive_target'
        angular,linear = {'joint_drive_position':('rad','m'), 'joint_drive_velocity':('rad/s','m/s'),
                          'feedforward_force':('N*m','N')}[field]
        if command.get('mode') != mode or command.get('units') != [angular]*34+[linear]*4:
            reasons.append('源驱动控制模式或物理单位发生变化：' + field)
    for name, shape in shapes.items():
        if name not in arrays or arrays[name].shape != shape or not np.isfinite(arrays[name]).all():
            reasons.append('源示范字段形状或数值无效：' + name)
    if reasons:
        return reasons
    mask = arrays['command__valid_substeps']
    counts = mask.sum(axis=1)
    if (t < 1 or mask.dtype != np.bool_ or np.any(counts <= 0)
            or not np.array_equal(mask, np.arange(15)[None] < counts[:, None])
            or np.any(counts[:-1] != 15)):
        reasons.append('源示范必须保留全部驱动子步；只有最后窗口可部分填充')
    frequency = profile.get('physics_frequency_hz', 0)
    if not isinstance(frequency, (float, int)) or not 249.99 < frequency < 250.01:
        reasons.append('源示范必须是原生 250 Hz 驱动序列')
    elif ('sim_time_ns' not in arrays or arrays['sim_time_ns'].shape != (t+1,)
          or not np.allclose(arrays['sim_time_ns'], np.r_[0, np.cumsum(counts)] / frequency * 1e9, rtol=0, atol=2)):
        reasons.append('源示范时间戳与驱动数量不符')
    for key in ('state__robot_base_pose_wxyz', 'state__object_pose_world_wxyz'):
        if not np.allclose(np.linalg.norm(arrays[key][..., 3:], axis=-1), 1, atol=2e-6):
            reasons.append('源示范位姿四元数不是单位长度')
    if not np.allclose(arrays['state__robot_base_pose_wxyz'], arrays['state__robot_base_pose_wxyz'][0], atol=1e-7):
        reasons.append('源示范机器人固定基座发生移动')
    grip = arrays['command__gripper_normalized'][mask]
    expected = np.stack([np.clip((arrays['command__joint_drive_position'][mask, JOINTS.index(side+'_joint7')] + .01) / .055, 0, 1)
                         for side in ('fl', 'fr')], axis=1)
    if not np.allclose(grip, expected, atol=2e-6):
        reasons.append('源夹爪请求与原始关节驱动映射不符')
    if metadata.get('quality', {}).get('native_success') is not True:
        reasons.append('源示范未通过原生成功判定')
    return reasons


def selected_episode(spec, index):
    episodes = spec['source']['manifest']['episodes']
    if not 0 <= index < len(episodes) or spec['request']['max_candidates'] > len(episodes):
        raise ValueError('Dataset replay cannot repeat finite source episodes')
    return episodes[(int(spec['request']['seed']) + index) % len(episodes)]


def load_source(spec, index):
    source = spec['source']
    manifest = read_manifest(source['directory'])
    validate_source_manifest(manifest)
    if manifest['sha256'] != source['manifest']['sha256']:
        raise ValueError('Native replay source manifest changed')
    entry = selected_episode(spec, index)
    metadata, arrays = read_episode(source['directory'], entry['path'])
    if (metadata['sha256'] != entry['sha256'] or metadata['source_family_id'] != entry['source_family_id']
            or metadata['split'] != spec['request']['split'] or metadata['split'] not in {'TRAIN', 'DEV'}):
        raise ValueError('Native replay source identity/family/split changed')
    reasons = source_reasons(spec['recipe'], metadata, arrays)
    if reasons:
        raise ValueError('; '.join(reasons))
    return metadata, arrays
