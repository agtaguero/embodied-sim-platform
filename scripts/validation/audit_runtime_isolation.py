#!/usr/bin/env python3
"""Audit active local runtime paths without importing GPU/simulation packages.

System libraries/interpreters remain operating-system dependencies. Historical
reports and package-origin metadata are not interpreted as active paths. Two
upstream RISE training-data example links are reported separately, never hidden.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from local_platform.instance_paths import instance_directory
from local_platform.installation_paths import NATIVE_BINDING_PATHS, NATIVE_SETTINGS_PATHS, installation_path

SYSTEM_ROOTS = (Path('/usr'), Path('/lib'), Path('/lib64'), Path('/bin'), Path('/sbin'))
SCOPES = ('.venv', '.runtimes', '.models', '.cache', 'apps/web/node_modules')
UPSTREAM_EXAMPLES = frozenset(
    f'.runtimes/sources/{source}/XPolicyLab/policy/RISE/data/RoboDojo_sim_v21_video_abot-lerobot'
    for source in ('robotwin-source', 'robodojo-source'))
PROBE = '''import json,sys,sysconfig,site,importlib.util
print(json.dumps(dict(executable=sys.executable,base_prefix=sys.base_prefix,
    prefix=sys.prefix,stdlib=sysconfig.get_path('stdlib'),sys_path=sys.path,
    user_site_enabled=site.ENABLE_USER_SITE,
    sources={name:(spec.origin if (spec:=importlib.util.find_spec(name)) else None)
             for name in ('robocasa','robosuite')})))
'''


def inside(path, directory):
    return path == directory or directory in path.parents


def permitted(path, root):
    return inside(path, root) or any(inside(path, system) for system in SYSTEM_ROOTS)


def audit(root, *, probe=True, data_dir=None):
    root = Path(root).resolve(strict=True)
    if not (root / '.sim-platform-root').is_file():
        raise ValueError('Missing project root marker')
    violations, exceptions, interpreters, probes, package_links = [], [], set(), [], []
    counts = Counter()
    for scope in SCOPES:
        base = root / scope
        if not base.exists():
            continue
        entries = [base]
        for parent, directories, files in os.walk(base, followlinks=False):
            directories[:] = [name for name in directories if name != '.git']
            entries.extend(Path(parent) / name for name in directories + files)
        for path in entries:
            counts['entries'] += 1
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                counts['symlinks'] += 1
                resolved = path.resolve()
                entry = dict(path=relative, target=os.readlink(path), resolved=str(resolved),
                             exists=resolved.exists())
                if relative in UPSTREAM_EXAMPLES:
                    exceptions.append({**entry, 'reason': 'upstream unused RISE training-data example'})
                elif not permitted(resolved, root):
                    violations.append(dict(kind='external_link', **entry))
                elif not resolved.exists():
                    # Extracted Conda packages are overlays: e.g. the Python
                    # package's linker link is fulfilled by binutils on install.
                    parts = Path(relative).parts
                    package = root.joinpath(*parts[:3])
                    installed = [prefix.joinpath(*parts[3:])
                                 for prefix in (root / '.runtimes/conda').glob('*')]
                    if (parts[:2] == ('.cache', 'conda') and len(parts) > 3
                            and (package / 'info/index.json').is_file()
                            and any(candidate.exists() and permitted(candidate.resolve(), root)
                                    for candidate in installed)):
                        package_links.append({**entry, 'reason': 'package overlay link resolves in installed local environment'})
                    else:
                        violations.append(dict(kind='broken_link', **entry))
            if path.name == 'pyvenv.cfg':
                interpreters.add(path.parent / 'bin/python')
            if (path.name.endswith(('.pth', '.egg-link')) or
                    path.name.startswith('__editable__') and path.suffix == '.py'):
                if 'site-packages' not in path.parts or not path.is_file():
                    continue
                text = path.read_text(errors='replace')
                for value in sorted(set(re.findall(r'/home/[^\s\x00\x27\x22;,}\]]+', text))):
                    if not inside(Path(value), root):
                        violations.append(dict(kind='external_import_path', path=relative, target=value))
    for parent in (root / '.runtimes/envs', root / '.runtimes/conda'):
        if parent.is_dir():
            for child in parent.iterdir():
                if (child / 'bin/python').is_file():
                    interpreters.add(child / 'bin/python')
    settings = instance_directory(root, data_dir) / 'settings.json'
    settings_present = settings.exists()
    if settings_present:
        def visit(value, location=''):
            if isinstance(value, dict):
                for key, item in value.items():
                    visit(item, location + '/' + key)
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    visit(item, location + '/' + str(index))
            elif isinstance(value, str) and value and (value.startswith('/') or
                    location.rsplit('/', 1)[-1] in (*NATIVE_SETTINGS_PATHS, 'python', 'source_path')):
                check_path(value, location, root)

        def check_path(value, location, owner):
            try:
                path = Path(installation_path(value, owner))
                if permitted(path.resolve(), root):
                    return path
            except (ValueError, OSError, RuntimeError):
                pass
            violations.append(dict(kind='external_setting', path=location, target=value))
            return None

        config = json.loads(settings.read_text())
        visit(config)
        for name in ('robotwin_execution', 'robocasa_execution'):
            value = config.get(name, {}).get('binding_path')
            if not value:
                continue
            try:
                binding = Path(installation_path(value, root))
                if not permitted(binding.resolve(), root):
                    continue
                if not binding.is_file():
                    violations.append(dict(kind='missing_binding', path=f'/{name}/binding_path', target=value))
                    continue
                document = json.loads(binding.read_text())
                if not isinstance(document, dict):
                    raise ValueError('Expected a native binding JSON object')
                for key in NATIVE_BINDING_PATHS:
                    if key in document:
                        check_path(document[key], f'/{name}/binding/{key}', root)
            except (OSError, ValueError, RuntimeError) as exc:
                violations.append(dict(kind='invalid_binding', path=f'/{name}/binding_path', target=str(exc)))
    visual = root / '.models/maniskill-visual.json'
    if visual.is_file():
        try:
            for key, record in json.loads(visual.read_text()).items():
                path = Path(installation_path(record['path'], visual.parent)).resolve()
                if not permitted(path, root):
                    violations.append(dict(kind='external_model', path=f'maniskill-visual/{key}', target=str(path)))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            violations.append(dict(kind='invalid_binding', path='.models/maniskill-visual.json', target=str(exc)))
    if probe:
        environment = dict(os.environ, PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
        environment.pop('PYTHONPATH', None)
        environment.pop('PYTHONHOME', None)
        for executable in sorted(interpreters):
            entry = dict(python=str(executable))
            try:
                result = subprocess.run([str(executable), '-I', '-B', '-c', PROBE],
                    cwd=root, env=environment, text=True, capture_output=True, timeout=30)
                if result.returncode:
                    raise ValueError((result.stderr or result.stdout)[-2000:])
                info = json.loads(result.stdout.strip().splitlines()[-1])
                entry.update(info)
                paths = [info['executable'], info['prefix'], info['base_prefix'], info['stdlib'],
                         *info['sys_path'], *info['sources'].values()]
                for path in paths:
                    if path and path.startswith('/') and not permitted(Path(path).resolve(), root):
                        violations.append(dict(kind='external_python_path', path=str(executable), target=path))
            except (OSError, ValueError, subprocess.SubprocessError, IndexError) as exc:
                entry['error'] = str(exc)
                violations.append(dict(kind='python_probe_failed', path=str(executable), error=str(exc)))
            probes.append(entry)
    return dict(schema_version='runtime-isolation-audit.v1', root=str(root),
                settings_path=str(settings), settings_present=settings_present,
                counts=dict(counts), python_probes=probes, violations=violations,
                upstream_training_examples=exceptions, passed=not violations,
                uninstalled_package_overlay_links=package_links,
                scope='active filesystem links, Python import paths, and current settings; current native bindings and visual checkpoint registrations')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--data-dir', type=Path, help='Instance directory (defaults to SIM_PLATFORM_DATA or .local-data/platform)')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--no-probe', action='store_true')
    args = parser.parse_args()
    result = audit(args.root, probe=not args.no_probe, data_dir=args.data_dir)
    raw = json.dumps(result, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        args.output.write_text(raw)
    print(json.dumps({key: result[key] for key in ('passed', 'settings_path', 'settings_present', 'counts',
                                                   'violations', 'upstream_training_examples')}, indent=2))
    return int(not result['passed'])


if __name__ == '__main__':
    raise SystemExit(main())
