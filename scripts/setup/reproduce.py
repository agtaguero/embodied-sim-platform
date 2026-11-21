"""Reproduce platform installations in dependency order, from committed inputs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.setup.runtime_installation import installation_environment

# Each phase owns its prerequisites. A single phase can be replayed after an interruption.
PHASES = {
    'local': (),
    'mesa': ('local',),
    'fixtures': ('local',),
    'browser': ('local',),
    'pusht-inputs': ('local',),
    'sources': ('local',),
    'cpu': ('local',),
    'robosuite': ('local',),
    'libero': ('local',),
    'maniskill': ('local',),
    'robocasa': ('local',),
    'simpler': ('local',),
    'robotwin': ('local',),
    'robodojo': ('local',),
    'isaacsim-6.2': ('local',),
    'isaaclab': ('isaacsim-6.2',),
    'benchmarks': ('libero', 'maniskill', 'robocasa', 'simpler', 'robotwin', 'robodojo', 'isaaclab'),
    'generation-libero': ('libero', 'mesa'),
    'generation-maniskill': ('maniskill',),
    'generation-robocasa': ('sources', 'robocasa', 'mesa'),
    'lerobot': ('local',),
    'generation': ('generation-libero', 'generation-maniskill', 'generation-robocasa', 'lerobot'),
    'benchmark-assets': ('maniskill',),
    'pi05': ('local',),
    'oft': ('local',),
    'groot17': ('local',),
    'cosmos': ('groot17',),
    'octo': ('local',),
    'robocasa-model': ('pi05',),
    'robodojo-model': ('local',),
    'robotwin-model': ('local',),
    'ppo-models': ('local',),
    'models': ('pi05', 'oft', 'cosmos', 'octo', 'robocasa-model', 'robodojo-model', 'robotwin-model', 'ppo-models'),
    'libero-reference': ('pi05', 'libero'),
    'robocasa-reference': ('robocasa-model', 'robocasa'),
    'reference-clients': ('libero-reference', 'robocasa-reference'),
    'public-trajectories': ('local',),
    'robocasa-archives': ('local',),
    'robocasa-trajectories': ('robocasa-archives', 'generation-robocasa'),
    'trajectories': ('public-trajectories', 'robocasa-trajectories'),
}
GROUPS = {'benchmarks', 'generation', 'models', 'reference-clients', 'trajectories'}
PROFILES = {'local': ('local',), 'ci': ('mesa', 'fixtures', 'browser'),
            'full': ('mesa', 'fixtures', 'browser', 'sources', 'cpu', 'robosuite', 'benchmarks', 'generation', 'models',
                     'reference-clients', 'trajectories', 'benchmark-assets')}


def phases(selected):
    ordered = []
    def add(name):
        if name not in ordered:
            for dependency in PHASES[name]:
                add(dependency)
            ordered.append(name)
    for name in selected:
        add(name)
    return ordered


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=PROFILES, default='local')
    parser.add_argument('--only', action='append', choices=PHASES, help='Run a phase and its prerequisites')
    parser.add_argument('--plan', action='store_true', help='Print phases without installing or contacting a provider')
    args = parser.parse_args()
    selected = phases(args.only or PROFILES[args.profile])
    if args.plan:
        print(json.dumps({'phases': selected, 'requirements': 'config/runtime-specs', 'trajectory_registry': 'config/generation'}))
        return 0
    env = installation_environment(ROOT)
    env.update(UV_PYTHON_DOWNLOADS='automatic', PYTHONDONTWRITEBYTECODE='1', GIT_LFS_SKIP_SMUDGE='1')
    if not env.get('SIM_PLATFORM_PYTHON'):
        env['UV_MANAGED_PYTHON'] = os.environ.get('UV_MANAGED_PYTHON', 'true')
    # Continue independent phases after an upstream outage and return a failing status.
    failed = []
    for phase in selected:
        if any(name in failed for name in PHASES[phase]):
            print(f'{phase}: prerequisite incomplete', file=sys.stderr)
            failed.append(phase)
            continue
        print(f'Preparing {phase}', flush=True)
        if phase in GROUPS:
            continue  # Aggregate phase, all installations ran as dependencies.
        cmd = [ROOT / 'scripts/setup/setup_local.sh'] if phase == 'local' else [
            ROOT / '.venv/bin/python', ROOT / 'scripts/setup/native_materials.py', phase]
        phase_env = env.copy()
        if phase in {'maniskill', 'robotwin', 'robodojo', 'isaacsim-6.2', 'isaaclab'}:
            # Concurrent multi-GiB CUDA and Kit transfers can stall the release servers.
            phase_env.setdefault('UV_HTTP_TIMEOUT', '120')
            phase_env.setdefault('UV_CONCURRENT_DOWNLOADS', '4')
        if phase == 'cosmos' and not env.get('HF_TOKEN_PATH'):
            # Keep local Hub login discoverable after the runtime HOME switches.
            user_cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
            hub = Path(os.environ.get('HF_HOME') or user_cache / 'huggingface').expanduser()
            if (hub / 'token').is_file():
                phase_env['HF_TOKEN_PATH'] = str((hub / 'token').absolute())
        if subprocess.run(cmd, cwd=ROOT, env=phase_env).returncode:
            failed.append(phase)
    if failed:
        print('Incomplete phases: ' + ', '.join(failed), file=sys.stderr)
    return int(bool(failed))


if __name__ == '__main__':
    raise SystemExit(main())
