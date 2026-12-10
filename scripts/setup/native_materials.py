"""Phase implementations shared by the full bootstrap and the CPU CI profile."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.native.software_egl_driver import driver_configuration
from scripts.setup.bootstrap_tools import checkout, download
from scripts.setup.runtime_installation import materialize_runtime

SPEC = ROOT / 'config/runtime-specs'
SOURCES = ROOT / '.runtimes/sources'
ENVS = ROOT / '.runtimes/envs'
CACHE = ROOT / '.cache/downloads'
UV = os.environ.get('UV_BIN') or ROOT / '.runtimes/tools/bin/uv'
SETUP = ROOT / 'scripts/setup'
PYTHON = ROOT / '.venv/bin/python'
PANDA_REVISION = 'b0655057a9df2abe39ea7fc989914ba6f248301c'


def config(path):
    return json.loads(path.read_text())


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def runtime(name, version):
    python = ENVS / name / 'bin/python'
    if not python.is_file():
        run(UV, 'venv', '--python', version, ENVS / name)
    return python


def ensure_host_packages(probe, packages):
    try:
        probe()
        return
    except (ValueError, OSError) as exc:
        if platform.freedesktop_os_release().get('ID') not in {'debian', 'ubuntu'}:
            raise RuntimeError(f'Install the system libraries for {", ".join(packages)}: {exc}') from exc
    apt = ['/usr/bin/apt-get']
    if os.geteuid() != 0:
        if not os.access('/usr/bin/sudo', os.X_OK):
            raise RuntimeError(f'Install {", ".join(packages)} as root or make sudo available')
        apt.insert(0, '/usr/bin/sudo')
    run(*apt, 'update')
    run(*apt, 'install', '-y', '--no-install-recommends', *packages)
    probe()


def mesa():
    ensure_host_packages(driver_configuration, ('libegl1', 'libegl-mesa0', 'libgl1-mesa-dri', 'libopengl0'))


def maniskill_host():
    def probe():
        # Registering ManiSkill's digital twins imports the published OpenCV wheel.
        ctypes.CDLL('libGL.so.1')
        ctypes.CDLL('libgthread-2.0.so.0')
    ensure_host_packages(probe, ('libgl1', 'libglib2.0-0'))


def fixtures():
    target = ROOT / '.runtimes/assets' / ('mujoco-menagerie-' + PANDA_REVISION[:12])
    checkout('https://github.com/google-deepmind/mujoco_menagerie.git', PANDA_REVISION, target, sparse='franka_emika_panda')
    if not (target / 'franka_emika_panda/panda.xml').is_file():
        raise RuntimeError('Missing Panda model in fixed menagerie checkout')


def browser():
    supplied = os.environ.get('PLAYWRIGHT_CHROMIUM')
    if supplied:
        if not Path(supplied).is_file() or not os.access(supplied, os.X_OK):
            raise ValueError(f'PLAYWRIGHT_CHROMIUM is not executable: {supplied}')
        return
    env = dict(os.environ)
    env.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(ROOT / '.cache/ms-playwright'))
    node = Path(env.get('SIM_PLATFORM_NODE_BIN_DIR', ROOT / '.runtimes/tools/node/bin')) / 'node'
    app = ROOT / 'apps/web'
    cli = [node, app / 'node_modules/playwright/cli.js']
    subprocess.run([*cli, 'install', 'chromium', '--only-shell'], env=env, cwd=app, check=True)
    launch = [node, '-e', "require('playwright').chromium.launch().then(browser => browser.close())"
              ".catch(error => { console.error(error.message); process.exitCode = 1 })"]
    probe = subprocess.run(launch, env=env, cwd=app, capture_output=True, text=True)
    if probe.returncode == 0:
        return
    missing_libraries = ('Host system is missing dependencies' in probe.stderr
                         or 'error while loading shared libraries' in probe.stderr)
    if not missing_libraries or platform.freedesktop_os_release().get('ID') not in {'ubuntu', 'debian'}:
        raise RuntimeError(probe.stderr.strip() or f'Chromium exited with status {probe.returncode}')
    print(probe.stderr, file=sys.stderr, flush=True)
    subprocess.run([*cli, 'install-deps', 'chromium-headless-shell'], env=env, cwd=app, check=True)
    subprocess.run(launch, env=env, cwd=app, check=True)


def sources():
    run(UV, 'python', 'install', '3.10.12', '3.11.16', '3.12.14')
    released = config(ROOT / 'config/generation/robocasa-mimicgen.json')['sources']
    for name, owner in [('mimicgen', 'robocasa-benchmark'), ('robomimic', 'ARISE-Initiative')]:
        source = released[name]
        checkout(f'https://github.com/{owner}/{name}.git', source['revision'], SOURCES / source['directory'])
    run(PYTHON, SETUP / 'prepare_pusht_position_controller.py')


def installed_packages(name, lock, *indices):
    python = runtime(name, '3.11.16')
    args = [UV, 'pip', 'install', '--python', python, '--no-deps', '-r', lock]
    for index in indices:
        args += ['--extra-index-url', index]
    if indices:
        args += ['--index-strategy', 'unsafe-best-match']
    run(*args)
    return python


def editable(python, *paths):
    run(UV, 'pip', 'install', '--python', python, '--no-deps', '--no-build-isolation', *(arg for p in paths for arg in ('-e', p)))


def robodojo():
    root = SOURCES / 'robodojo-source'
    spec = config(SPEC / 'robodojo/source.json')
    checkout(spec['repository'], spec['revision'], root, submodules=True)
    py = installed_packages('robodojo', SPEC / 'robodojo/packages.lock',
                            'https://pypi.nvidia.com', 'https://download.pytorch.org/whl/cu128')
    lab = root / 'third_party/IsaacLab/source'
    editable(py, *(lab / name for name in ('isaaclab', 'isaaclab_assets', 'isaaclab_tasks', 'isaaclab_mimic', 'isaaclab_rl')), root / 'third_party/curobo')
    run(PYTHON, '-m', 'local_platform.robodojo.runtime_tools', '--project-root', ROOT, '--initialize')
    revision = config(SPEC / 'robodojo/asset-source.json')['revision']
    run(PYTHON, SETUP / 'setup_robodojo_assets.py', 'assets', '--destination',
        ROOT / '.runtimes/assets/robodojo' / revision, '--initialize-native')


def benchmark_assets():
    run(SETUP / 'setup_maniskill.sh', '--assets-only', '--assets', 'all')


def pusht_inputs():
    from scripts.setup.prepare_maniskill_public_replays import prepare
    from scripts.setup.trajectory_materials import archive
    row = next(row for row in config(ROOT / 'config/generation/maniskill-public-replays.json')['sources']
               if row['task_id'] == 'PushT-v1')
    path = archive(row['archive'])
    run(PYTHON, SETUP / 'prepare_pusht_position_controller.py')
    prepare(ROOT, path, row['task_id'])
    ppo_models(row['task_id'])


def generation_libero():
    run(SETUP / 'setup_libero_reference.sh')
    run(PYTHON, SETUP / 'setup_generation_libero.py')


def generation_maniskill():
    run(PYTHON, SETUP / 'setup_generation_maniskill.py')


def lerobot():
    py = runtime('lerobot-export', '3.11.16')
    run(UV, 'pip', 'install', '--python', py, '--no-deps', '--require-hashes',
        '--extra-index-url', 'https://download.pytorch.org/whl/cpu', '--index-strategy', 'unsafe-best-match',
        '-r', ROOT / 'config/requirements/lerobot-export.lock.txt')


def generation_robocasa():
    from local_platform import robocasa_assets
    base = ENVS / 'generation-robocasa'
    if not (base / 'bin/python').is_file():
        materialize_runtime(ROOT, base, ENVS / 'robocasa')
    installed_packages('generation-robocasa', SPEC / 'robocasa/replay-imports.lock', 'https://download.pytorch.org/whl/cpu')
    py = installed_packages('generation-robocasa-mimicgen', SPEC / 'robocasa/mimicgen-packages.lock')
    editable(py, *(SOURCES / name for name in ('robocasa-source', 'robocasa-robosuite-source', 'robocasa-robomimic-source', 'robocasa-mimicgen-source')))
    manifest = ROOT / robocasa_assets.MANIFEST
    if not manifest.exists():
        robocasa_assets.prepare_manifest(ROOT)


def octo():
    run(SETUP / 'setup_octo.sh')
    run(PYTHON, SETUP / 'setup_octo_models.py', 'octo-small', 'octo-base', 't5-base')


def robocasa_model():
    run(PYTHON, SETUP / 'setup_robocasa_pi05.py', '--execute')
    donor = ENVS / 'policy-pi05'
    target = ENVS / 'policy-pi05-robocasa'
    if not (target / 'bin/python').is_file():
        materialize_runtime(ROOT, target, donor)
    run(UV, 'pip', 'install', '--python', target / 'bin/python', '--no-deps', '-r', SPEC / 'policy-pi05-robocasa/runtime-extra.lock')


def robodojo_model():
    dojo = config(SPEC / 'robodojo/source.json')
    checkout(dojo['repository'], dojo['revision'], SOURCES / 'robodojo-source', submodules=True)
    py = installed_packages('policy-robodojo-pi05', SPEC / 'policy-robodojo-pi05/packages.lock')
    project = SOURCES / 'robodojo-source/XPolicyLab/policy/Pi_05/openpi'
    editable(py, project, project / 'packages/openpi-client')
    tokenizer = config(SPEC / 'policy-robodojo-pi05/source.json')['tokenizer']
    download(tokenizer['url'], ROOT / '.models/robodojo-pi05-tokenizer/openpi/big_vision/paligemma_tokenizer.model', tokenizer['sha256'])
    revision = config(SPEC / 'robodojo/asset-source.json')['revision']
    for seed in range(3):
        component = f'pi05-seed{seed}'
        run(PYTHON, SETUP / 'setup_robodojo_assets.py', component, '--destination', ROOT / '.models' / ('robodojo-' + component) / revision)


def robotwin_model():
    from scripts.setup.install_robotwin_pi05_archive import OFFICIAL
    from local_platform.robotwin_execution.installation import _installation
    from scripts.setup.bootstrap_tools import sha256
    target = ROOT / '.models/robotwin-pi05-native'
    if target.exists():
        _, _, inventory = _installation(target)
        for name, item in inventory.items():
            if sha256(target / name) != item['sha256']:
                raise ValueError('Installed RoboTwin checkpoint differs: ' + name)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    archive = download(OFFICIAL.url, CACHE / 'robotwin-pi05' / Path(OFFICIAL.url).name, OFFICIAL.sha256)
    run(PYTHON, SETUP / 'install_robotwin_pi05_archive.py', '--archive', archive, '--destination', target, '--execute')


def ppo_models(task=None):
    spec = config(SPEC / 'maniskill/ppo-checkpoints.json')
    revision = spec['maniskill_revision']
    base = 'https://raw.githubusercontent.com/mani-skill/ManiSkill/' + revision + '/examples/baselines/ppo/'
    for key in ('native_evaluator', 'training_evaluator'):
        item = spec[key]
        download(base + Path(item['path']).name, ROOT / item['path'], item['sha256'])
    example = spec['official_example']
    download(base + 'README.md', ROOT / example['readme_path'], example['readme_sha256'])
    base = f"https://huggingface.co/datasets/{spec['checkpoint_repository']}/resolve/{spec['checkpoint_revision']}/demos"
    for item in spec['checkpoints']:
        if task and item['task_id'] != task:
            continue
        for kind in ('checkpoint', 'metadata'):
            entry = item[kind]
            target = ROOT / entry['path']
            download(f"{base}/{item['task_id']}/rl/{target.name}", target, entry['sha256'])


def phase_actions():
    from scripts.setup.trajectory_materials import public_trajectories, robocasa_archives, robocasa_trajectories
    actions = {fn.__name__.replace('_', '-'): fn for fn in
               (sources, mesa, fixtures, browser, pusht_inputs, robodojo, benchmark_assets, generation_libero,
                generation_maniskill, generation_robocasa, lerobot, octo, robocasa_model, robodojo_model,
                robotwin_model, ppo_models, public_trajectories, robocasa_archives, robocasa_trajectories)}
    for name in ('cpu', 'robosuite', 'isaacsim-6.2', 'isaaclab'):
        actions[name] = lambda name=name: run(SETUP / 'setup_runtimes.sh', name)
    for benchmark in ('libero', 'simpler', 'robocasa', 'robotwin'):
        actions[benchmark] = lambda name=benchmark: run(SETUP / f'setup_{name}.sh',
            *(['assets'] if name in ('robocasa', 'robotwin') else []))
    actions['maniskill'] = lambda: run(SETUP / 'setup_maniskill.sh', '--cuda', '--ppo-evaluation')
    for name in ('pi05', 'oft', 'groot17'):
        actions[name] = lambda name=name: run(SETUP / f'setup_{name}.sh')
    actions['cosmos'] = lambda: run(SETUP / 'setup_groot17.sh', '--cosmos')
    actions['robocasa-reference'] = lambda: run(SETUP / 'setup_robocasa_reference.sh')
    actions['libero-reference'] = lambda: run(PYTHON, ROOT / 'scripts/validation/prepare_pi05_official_libero.py', '--project-root', ROOT)
    return actions


if __name__ == '__main__':
    actions = {**phase_actions(), 'maniskill-host': maniskill_host}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=actions)
    actions[parser.parse_args().phase]()
