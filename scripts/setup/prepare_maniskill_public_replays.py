"""Prepare registered ManiSkill sources from a verified, locally retained official ZIP."""
import argparse
import errno
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.source_integrity import checked_file
from local_platform.generation.maniskill_public_sources import bindings, source_identity
from scripts.setup.bootstrap_tools import directory_lock


def prepare_profile(root, archive_path, prepare_source):
    parent = root / '.local-data/source-replay'
    parent.mkdir(parents=True, exist_ok=True)
    with directory_lock(parent):
        return prepare_source(root, archive_path=archive_path)


def prepare(root, archive_path, task):
    sources = [s for s in bindings() if s['task_id'] == task]
    if not sources:
        raise ValueError(f'No registered public replay archive for {task}')
    checked_file(archive_path, sources[0]['archive'], fresh=True)
    parent = root / '.local-data/source-replay'
    parent.mkdir(parents=True, exist_ok=True)
    if task == 'PushT-v1':
        from local_platform.generation.source_replay_pusht_pos.source import prepare as prepare_position
        from local_platform.generation.source_replay_pusht_pose.source import prepare as prepare_pose
        for prepare_existing in (prepare_position, prepare_pose):
            prepare_profile(root, archive_path, prepare_existing)
    with zipfile.ZipFile(archive_path) as archive:
        for source in sources:
            if source['archive'] != sources[0]['archive']:
                raise ValueError('Task source refers to another archive')
            destination = parent / source['id']
            if not destination.exists():
                with tempfile.TemporaryDirectory(dir=parent) as name:
                    staging = Path(name)/'source'
                    staging.mkdir()
                    for filename, expected in source['files'].items():
                        entries = [e for e in archive.infolist() if e.filename == expected['member']]
                        if len(entries) != 1 or entries[0].file_size != expected['size_bytes']:
                            raise ValueError('Missing or ambiguous archive member '+expected['member'])
                        with archive.open(entries[0]) as inp, (staging/filename).open('xb') as out:
                            shutil.copyfileobj(inp, out, 1024**2)
                        checked_file(staging/filename, expected, fresh=True)
                    try:
                        staging.rename(destination)
                    except OSError as exc:
                        if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                            raise
            current = source_identity(source['id'], root, fresh=True)
            print(source['id'], len(current['episodes']), current['files']['trajectory.h5']['sha256'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task')
    parser.add_argument('archive', type=Path)
    parser.add_argument('--runtime-root', type=Path, default=ROOT)
    args = parser.parse_args()
    prepare(args.runtime_root.resolve(), args.archive, args.task)
