"""Exercise the worker catalog using only its Docker COPY sources."""
from pathlib import Path
import shutil
import subprocess
import sys


def test_capture_catalog_imports_from_packaged_worker_sources(tmp_path):
    source = Path(__file__).resolve().parents[2]
    app = tmp_path / 'app'
    dockerfile = (source / 'config/kubernetes/Dockerfile.worker').read_text()
    for line in dockerfile.splitlines():
        if line.startswith('COPY '):
            _, name, container = line.split()
            target = app / Path(container).relative_to('/app')
            if (source / name).is_dir():
                shutil.copytree(source / name, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / name, target)
    subprocess.run([sys.executable, '-B', '-c', 'import json, local_platform.cluster_pod.handlers; '
                    'from local_platform.generation.capture_catalog import EVIDENCE, PORTABLE_ID; '
                    'assert json.loads(EVIDENCE.read_text())["recipes"][PORTABLE_ID]["accepted_episodes"] > 0'],
                   cwd=app, env={'PYTHONPATH': str(app)}, check=True)
