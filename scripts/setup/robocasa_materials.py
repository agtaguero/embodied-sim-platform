"""Install registered RoboCasa demonstrations using the task's declared converter."""
import importlib
from pathlib import Path
import shutil
import tarfile
from tempfile import TemporaryDirectory

from local_platform.data_assets.dataset import atomic_json
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.generation.provider_registry import registration
from local_platform.native.content import digest, safe_path


def converter(task):
    entries = registration(task['runtime']['provider_id'])['sources']
    modules = [Path(path).stem for path in entries
               if path.startswith('local_platform/generation/robocasa_mimicgen_')
               and path.endswith('_source.py') and Path(path).stem != 'robocasa_mimicgen_tasks_source']
    if not modules:
        return base
    name, = modules
    module = importlib.import_module('local_platform.generation.' + name)
    if module.SOURCE_IDS.get(task['task_id']) != task['source']['id']:
        raise ValueError('Registered converter and released source differ for ' + task['task_id'])
    return module


def install_task(root, task, archive):
    task_id = task['task_id']
    module = converter(task)
    if module is base:
        return base.install_source(task_id, root, archive)
    source = base.definition(task_id)
    destination = safe_path(root / '.local-data/source-replay', source['id'])
    if destination.exists():
        if digest(module.build_index(destination / 'data', root, source)) != source['source_index_sha256']:
            raise ValueError('Installed task source differs: ' + task_id)
    else:
        base.checked_file(archive, source, fresh=True)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as tmp:
            stage = Path(tmp) / 'source'
            data = stage / 'data'
            data.mkdir(parents=True)
            seen = set()
            total = 0
            with tarfile.open(archive, 'r:') as packed:
                for entry in packed:
                    name = base.relative_path(entry.name)
                    total += entry.size
                    if entry.name in seen or not (entry.isdir() or entry.isfile()) or total > source['size_bytes']:
                        raise ValueError('Unexpected released archive member: ' + entry.name)
                    seen.add(entry.name)
                    if (entry.isdir() or len(name.parts) < 3 or name.parts[0] != 'lerobot'
                            or name.parts[1] not in {'extras', 'data', 'meta'}):
                        continue
                    target = data.joinpath(*name.parts[1:])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with packed.extractfile(entry) as reader, target.open('xb') as writer:
                        shutil.copyfileobj(reader, writer, 1024 * 1024)
            index = module.build_index(data, root, source)
            if digest(index) != source['source_index_sha256']:
                raise ValueError('Released archive differs from task index: ' + task_id)
            atomic_json(stage / 'manifest.json', dict(schema_version='robocasa-registry-source.v1',
                                                      source=source, index=index))
            stage.rename(destination)
    return base.source_identity(task_id, root, fresh=True)
