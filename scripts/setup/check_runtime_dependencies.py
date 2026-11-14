#!/usr/bin/env python3
"""Check effective runtime dependencies without rewriting upstream metadata.

An explicit profile may exclude only the exact, incompatible upstream
requirements listed in dependency-profiles.json. All other requirements and the
profile's own pins must pass. This is not a claim of full upstream environment compatibility.
"""
import argparse
import json
from pathlib import Path
import subprocess

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

PROBE = """import importlib.metadata as m,json,sys,platform
print(json.dumps({'python':platform.python_version(),'marker_environment':{
 'python_version':'.'.join(platform.python_version_tuple()[:2]),
 'python_full_version':platform.python_version(),'sys_platform':sys.platform,
 'platform_machine':platform.machine(),'extra':''},'distributions':[
 {'name':d.metadata['Name'],'version':d.version,'requires':d.requires or []}
 for d in m.distributions() if d.metadata.get('Name')]}))
"""


def evaluate(inventory, profile):
    versions = {canonicalize_name(d['name']): d['version'] for d in inventory['distributions']}
    exceptions = {(canonicalize_name(name), str(Requirement(req)))
                  for name, reqs in profile.get('upstream_compatibility_exceptions', {}).items() for req in reqs}
    failures, excluded, seen = [], [], set()
    def valid(req):
        version = versions.get(canonicalize_name(req.name))
        return version is not None and (not req.specifier or req.specifier.contains(version, prereleases=True))
    for text in profile.get('require', []):
        if not valid(Requirement(text)):
            failures.append({'package': 'runtime-profile', 'requirement': text})
    for name in profile.get('require_absent', []):
        if canonicalize_name(name) in versions:
            failures.append({'package': name, 'error': 'training-only package is outside this inference profile'})
    for dist in inventory['distributions']:
        name = canonicalize_name(dist['name'])
        for text in dist['requires']:
            req = Requirement(text)
            if req.marker and not req.marker.evaluate(inventory['marker_environment']):
                continue
            key = (name, str(req))
            if key in exceptions:
                seen.add(key)
                excluded.append({'package': name, 'requirement': str(req), 'installed': versions.get(canonicalize_name(req.name))})
            elif not valid(req):
                failures.append({'package': name, 'requirement': str(req), 'installed': versions.get(canonicalize_name(req.name))})
    # A changed upstream declaration must trigger review rather than silently
    # retaining an obsolete waiver for a different source revision.
    for name, req in sorted(exceptions - seen):
        failures.append({'package': name, 'requirement': req, 'error': 'declared exception not found in installed upstream metadata'})
    return {'passed': not failures, 'failures': failures, 'upstream_compatibility_exceptions': excluded}


def inspect(root, name, profiles):
    python = Path(root) / '.runtimes/envs' / name / 'bin/python'
    inventory = json.loads(subprocess.check_output([str(python), '-I', '-B', '-c', PROBE], text=True, timeout=60))
    profile = profiles.get(name, {})
    return {'environment': name, 'python': inventory['python'], 'scope': profile.get('scope', 'All declared base dependencies'),
            **evaluate(inventory, profile)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--environment', action='append')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    profiles = json.loads((Path(__file__).resolve().parents[2] / 'config/runtime-specs/dependency-profiles.json').read_text())['profiles']
    names = args.environment or sorted(p.name for p in (args.root / '.runtimes/envs').iterdir() if (p / 'pyvenv.cfg').is_file())
    results = [inspect(args.root, name, profiles) for name in names]
    value = {'schema_version': 'runtime-dependency-check.v1', 'passed': all(r['passed'] for r in results), 'environments': results}
    if args.report:
        with args.report.open('x') as stream:
            json.dump(value, stream, indent=2); stream.write('\n')
    print(json.dumps(value, indent=2))
    return 0 if value['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
