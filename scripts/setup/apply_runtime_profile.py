#!/usr/bin/env python3
"""Apply pinned runtime repairs, with host-idle checks and package rollback bytes.

Only explicit profiles may be installed. Official source metadata is untouched.
Offline resolution is attempted first; cache misses may use the official PyPI
index. Original package files, versions and installation output stay in journal.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.setup.runtime_installation import installation_environment, install_from_cache, project_uv
from scripts.dev.isolate_runtime_environments import _require_idle
from scripts.dev.compact_uv_cache import load_exemptions
from scripts.setup.check_runtime_dependencies import inspect

FILES = """import importlib.metadata as m,json,sys
names=json.loads(sys.argv[1]);result={}
for name in names:
 try:d=m.distribution(name)
 except m.PackageNotFoundError:result[name]={'version':None,'files':[]};continue
 result[name]={'version':d.version,'files':[str(d.locate_file(f)) for f in d.files or []]}
print(json.dumps(result))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--environment', required=True)
    parser.add_argument('--journal', type=Path, required=True)
    parser.add_argument('--process-exemptions', type=Path)
    parser.add_argument('--expect-process-exemptions-sha256')
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    profiles = json.loads((Path(__file__).resolve().parents[2] / 'config/runtime-specs/dependency-profiles.json').read_text())['profiles']
    profile = profiles[args.environment]
    target = root / '.runtimes/envs' / args.environment
    if target.is_symlink() or target.resolve(strict=True) != target or not (target / 'pyvenv.cfg').is_file():
        raise ValueError('Expected a concrete existing environment')
    exemptions = load_exemptions(args.process_exemptions, args.expect_process_exemptions_sha256)
    host = _require_idle([target], exemptions)
    journal = args.journal.resolve()
    if journal.is_relative_to(target):
        raise ValueError('Journal must be outside the repaired environment')
    journal.mkdir(parents=True, exist_ok=False)
    environment = installation_environment(root)
    environment.update(UV_DEFAULT_INDEX='https://pypi.org/simple', PYTHONDONTWRITEBYTECODE='1')
    python = target / 'bin/python'
    names = [text.split('==')[0] for text in profile['install']] + profile.get('remove', [])
    original = json.loads(subprocess.check_output([str(python), '-I', '-B', '-c', FILES, json.dumps(names)], text=True))
    rows, seen = [], set()
    with tarfile.open(journal / 'original-packages.tar.gz', 'w:gz', dereference=False) as archive:
        for dist in original.values():
            for value in dist['files']:
                path = Path(os.path.abspath(value))
                if path in seen or not path.exists():
                    continue
                if not path.is_relative_to(target) or path.resolve() != path:
                    raise ValueError('Package backup cannot follow external files: ' + str(path))
                seen.add(path)
                relative = str(path.relative_to(target))
                rows.append({'path': relative, 'bytes': path.stat().st_size,
                             'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
                archive.add(path, arcname=relative, recursive=False)
    (journal / 'before.json').write_text(json.dumps({'host': host, 'profile': profile, 'packages': original, 'files': rows}, indent=2)+'\n')
    command = [project_uv(root, environment), 'pip', 'install', '--python', str(python),
               '--no-deps', '--link-mode', 'copy', '--default-index', 'https://pypi.org/simple', *profile['install']]
    with (journal / 'install.log').open('x') as log:
        # Capture both cache-probe diagnostics and the actual install command.
        print(json.dumps(command), file=log, flush=True)
        if profile.get('remove'):
            subprocess.run([project_uv(root, environment), 'pip', 'uninstall', '--python', str(python),
                            *profile['remove']], check=True, env=environment, stdout=log, stderr=subprocess.STDOUT)
        if profile['install'] and not install_from_cache(command, environment=environment):
            subprocess.run(command, check=True, env=environment, stdout=log, stderr=subprocess.STDOUT)
    result = inspect(root, args.environment, profiles)
    (journal / 'after.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
