"""Strict finite official replay sources, configured by reviewed task bindings."""
from pathlib import Path
import shutil
import tempfile
import zipfile
import numpy as np
from local_platform.data_assets.dataset import atomic_json, read_json
from ..source_replay import checked_file, file_hash, validate_hdf5_links

ROOT = Path(__file__).resolve().parents[3]

class ReplaySource:
    def __init__(self, key):
        self.profile = read_json(ROOT / 'config/generation/maniskill-replay-profiles' / (key + '.json'))
        self.registry_path = ROOT / self.profile['registry']
        self.label = self.profile['task_id'].removesuffix('-v1')

    def registry(self):
        value = read_json(self.registry_path)
        source = value['source']
        if (value.get('schema_version') != self.profile["schema_version"]
                or value.get('runtime_version') != '3.0.1' or value.get('native_horizon') != self.profile["horizon"]
                or source.get('id') != self.profile["source_id"] or source.get('recipe_id') != self.profile["recipe_id"]
                or source.get('task_id') != self.profile["task_id"] or source.get('robot_id') != self.profile["robot_id"]
                or source.get('control_mode') != self.profile["control_mode"] or source.get('benchmark_id') != 'maniskill'
                or source['sha256'] != source['archive']['sha256']):
            raise ValueError(f'Invalid isolated official {self.label} replay registry')
        return value


    def definition(self, source_id=None):
        source_id = self.profile["source_id"] if source_id is None else source_id
        if source_id != self.profile["source_id"]:
            raise ValueError(f'Unregistered {self.label} replay source')
        return self.registry()['source']


    def definitions(self):
        return [self.definition()]


    def metadata_index(self, metadata, source):
        binding = source['source_metadata_binding']
        if {key: value for key, value in metadata.items() if key != 'episodes'} != binding:
            raise ValueError(f'Official {self.label} collection metadata differs from its fixed binding')
        episodes = metadata.get('episodes', [])
        if not isinstance(episodes, list) or len(episodes) != source['episode_count']:
            raise ValueError(f'Official {self.label} source episode count differs')
        # Metadata order is authoritative: official IDs are sparse (95 is absent).
        # Do not synthesize, sort, or use the numeric episode ID as a list index.
        result = []
        for item in episodes:
            if (not isinstance(item, dict) or type(item.get('episode_id')) is not int or item['episode_id'] < 0
                or (self.profile['episode_id_limit'] is not None and item['episode_id'] >= self.profile['episode_id_limit'])
                    or type(item.get('episode_seed')) is not int or not 0 <= item['episode_seed'] < 2**32
                    or type(item.get('elapsed_steps')) is not int or not 1 <= item['elapsed_steps'] <= self.profile["horizon"]
                    or item.get('control_mode') != self.profile["control_mode"] or item.get('reset_kwargs') != {}
                    or type(item.get('success')) is not bool):
                raise ValueError(f'Official {self.label} episode metadata is incompatible')
            result.append({'key': 'traj_' + str(item['episode_id']), 'seed': item['episode_seed'],
                           'steps': item['elapsed_steps'], 'source_success': item['success']})
        if len({item['key'] for item in result}) != len(result):
            raise ValueError(f'Repeated official {self.label} source episode')
        return result


    def source_identity(self, source_id, runtime_root, *, fresh=False):
        source = self.definition(source_id)
        directory = Path(runtime_root).resolve() / '.local-data/source-replay' / source_id
        path = directory / 'manifest.json'
        if directory.is_symlink() or path.is_symlink() or not path.is_file():
            raise ValueError(f'Official {self.label} source has not been prepared: ' + source_id)
        if directory.resolve() != directory:
            raise ValueError(f'Official {self.label} source path must not contain links')
        files = {name: checked_file(directory / name, expected, fresh=fresh)
                 for name, expected in source['files'].items()}
        metadata = read_json(directory / 'trajectory.json')
        episodes = self.metadata_index(metadata, source)
        manifest = read_json(path)
        if (manifest.get('schema_version') != 'generation-source.v1'
                or manifest.get('source') != source or manifest.get('episodes') != episodes):
            raise ValueError(f'Official {self.label} source manifest differs from pinned bytes/index')
        # Whole-file SHA checks freeze every array. Catalogue reads only JSON; finite
        # selected episode payloads are structurally checked once by load_episode.
        return {'source': source, 'directory': str(directory), 'files': files,
                'source_metadata': source['source_metadata_binding'], 'episodes': episodes,
                'manifest_sha256': file_hash(path)}


    def prepare(self, runtime_root, *, archive_path):
        """Copy only two exact data members from the retained official archive, offline."""
        source = self.definition()
        root = Path(runtime_root).resolve()
        directory = root / '.local-data/source-replay' / self.profile["source_id"]
        if directory.exists():
            return self.source_identity(self.profile["source_id"], root, fresh=True)
        checked_file(archive_path, source['archive'], fresh=True)
        directory.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="." + self.profile["source_id"] + "-", dir=directory.parent))
        try:
            with zipfile.ZipFile(archive_path) as archive:
                for name, expected in source['files'].items():
                    entries = [item for item in archive.infolist() if item.filename == expected['member']]
                    if len(entries) != 1 or entries[0].file_size != expected['size_bytes']:
                        raise ValueError(f'Official {self.label} archive member differs')
                    with archive.open(entries[0]) as src, (staging / name).open('xb') as dst:
                        shutil.copyfileobj(src, dst, 1024**2)
                    checked_file(staging / name, expected, fresh=True)
            episodes = self.metadata_index(read_json(staging / 'trajectory.json'), source)
            atomic_json(staging / 'manifest.json', {'schema_version': 'generation-source.v1',
                                                   'source': source, 'episodes': episodes})
            staging.rename(directory)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return self.source_identity(self.profile["source_id"], root, fresh=True)


    def verify_source(self, spec, identity_reader=None):
        recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
        expected = {'id': self.profile["recipe_id"], 'provider': self.profile["provider"], 'method': 'SOURCE_REPLAY',
                    'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'task_id': self.profile["task_id"],
                    'robot_id': self.profile["robot_id"], 'control_mode': self.profile["control_mode"], 'official_source_id': self.profile["source_id"]}
        if any(recipe.get(key) != value for key, value in expected.items()):
            raise ValueError(f'Unregistered {self.label} task/robot/controller/source replay binding')
        current = (identity_reader or self.source_identity)(self.profile["source_id"], execution['runtime_root'], fresh=True)
        if execution.get('official_source') != current:
            raise ValueError(f'Official {self.label} source changed after plan freeze')
        if not 1 <= int(request['max_candidates']) <= len(current['episodes']):
            raise ValueError(f'Candidate budget exceeds the finite official {self.label} source')
        return current


    def load_episode(self, source, episode):
        """Read the exact selected command array; batch only the single native reset state."""
        import h5py
        with h5py.File(Path(source['directory']) / 'trajectory.h5', 'r') as data:
            if not isinstance(data.get(episode['key'], getlink=True), h5py.HardLink):
                raise ValueError(f'Official {self.label} episode must be a local hard link')
            group = data[episode['key']]
            validate_hdf5_links(group)
            steps = episode['steps']
            raw = group['actions']
            if raw.shape != (steps, self.profile["action_dimension"]) or raw.dtype != np.dtype('float32'):
                raise ValueError(f'{self.label} source requires float32 T x {self.profile["action_dimension"]} raw commands')
            actions = raw[:]
            if not np.isfinite(actions).all():
                raise ValueError(f'Nonfinite official {self.label} source command')
            leaves = {}
            def collect(name, value):
                if isinstance(value, h5py.Dataset):
                    leaves[name] = value
            group['env_states'].visititems(collect)
            layout = source['source']['state_layout']
            if set(leaves) != set(layout):
                raise ValueError(f'{self.label} source full state fields differ')
            initial = {}
            for name, width in layout.items():
                dataset = leaves[name]
                if dataset.shape != (steps + 1, width) or dataset.dtype != np.dtype('float32'):
                    raise ValueError(f'{self.label} source state requires exact float32 T+1 native layout')
                values = dataset[:]
                if not np.isfinite(values).all():
                    raise ValueError(f'Nonfinite official {self.label} source state')
                category, key = name.split('/')
                # Preserve an explicit singleton batch for the complete native initial state.
                initial.setdefault(category, {})[key] = values[0:1].copy()
        return actions, initial
