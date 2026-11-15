"""Small pre-retirement recorder outputs; never native acceptance evidence."""
from pathlib import Path
import zipfile


def legacy_rollout(directory, outcome='task-failure'):
    with zipfile.ZipFile(Path(__file__).parents[1]/'fixtures/legacy-model-rollout'/f'{outcome}.zip') as archive:
        archive.extractall(directory)
    return directory
