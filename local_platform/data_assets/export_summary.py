"""Publication-time format hints, bound by the immutable dataset manifest."""
from types import SimpleNamespace

import numpy as np

from local_platform.data_assets.dataset import source_fingerprint
from local_platform.native.content import digest
from .lerobot_schema import feature_mapping


class ExportSummary:
    def __init__(self):
        self.profiles, self.fields, self.commands = {}, None, []
        self.reasons, self.lerobot_reasons = set(), set()
        self.lerobot_schema, self.families, self.count = None, {}, 0

    def add(self, metadata, arrays):
        fps = max(1, round(1e9 / float(np.median(np.diff(arrays['sim_time_ns'])))))
        self._add(metadata, arrays, fps, source_fingerprint(metadata, arrays))

    def add_metadata(self, metadata):
        headers = {key: SimpleNamespace(shape=tuple(spec['shape']), ndim=len(spec['shape']), dtype=np.dtype(spec['dtype']))
                   for key, spec in metadata['arrays'].items()}
        self._add(metadata, headers, None, None)

    def _add(self, metadata, arrays, fps, fingerprint):
        self.count += 1
        profile = metadata['profile']
        self.profiles[digest(profile)] = profile
        fields = {key: {'shape': list(value.shape[1:]), 'dtype': str(value.dtype)}
                  for key, value in arrays.items() if key.startswith(('obs__', 'command__'))}
        if self.fields is not None and self.fields != fields:
            self.reasons.add('轨迹的观测或控制数组结构不一致')
        self.fields = fields
        self.commands = [key for key in arrays if key.startswith('command__')]
        if len(self.commands) != 1 or arrays[self.commands[0]].ndim != 2 or arrays[self.commands[0]].dtype.kind not in 'if':
            self.reasons.add('robomimic 离线布局只接受单个二维数值动作；密集控制可用原样 HDF5 或保留原维度的 LeRobot v3')
        if not all(profile.get(key) for key in ('robot_id', 'control_mode')) or not isinstance(profile.get('command_fields'), dict):
            self.reasons.add('动作映射缺少 robot_id、control_mode 或 command_fields 语义')
        elif len(self.commands) == 1:
            key = self.commands[0]
            field = profile['command_fields'].get(key, profile['command_fields'].get(key.removeprefix('command__'), {}))
            if not isinstance(field, dict) or not field.get('units'):
                self.reasons.add('动作字段必须声明单位')
        if not metadata['quality'].get('accepted') or metadata['quality'].get('native_success') is not True:
            self.lerobot_reasons.add('LeRobot v3 仅发布通过质检且原生成功的轨迹')
        current = (feature_mapping(arrays), digest(profile), fps)
        if self.lerobot_schema is not None and self.lerobot_schema != current:
            self.lerobot_reasons.add('LeRobot v3 导出要求一致的字段、机器人控制规格及标称采样频率')
        self.lerobot_schema = current
        if not profile.get('robot_id') or not profile.get('control_mode') or not profile.get('command_fields'):
            self.lerobot_reasons.add('LeRobot v3 缺少机器人、控制方式或动作字段语义')
        for family in (metadata.get('source_family_id'), fingerprint):
            if not family:
                continue
            if family in self.families and self.families[family] != metadata['split']:
                self.lerobot_reasons.add('同源轨迹不能跨训练、验证或测试划分')
            self.families[family] = metadata['split']

    def result(self):
        if not self.count:
            self.reasons.add('空数据集不能导出为训练样本')
            self.lerobot_reasons.add('LeRobot v3 需要已发布的非空合格数据集')
        if len(self.profiles) > 1:
            self.reasons.add('不同 profile 不能拼接为同一 robomimic 训练数据集')
        return {'schema_version': 'dataset-export-summary.v1',
                'lerobot_v3': {'supported': not self.lerobot_reasons, 'reasons': sorted(self.lerobot_reasons)},
                'robomimic_hdf5': {'supported': not self.reasons, 'reasons': sorted(self.reasons),
                    'action_keys': self.commands, 'fields': self.fields or {}, 'profiles': list(self.profiles.values())}}
