"""Acquire registered training/replay sources. Use each benchmark's native importer."""
from functools import lru_cache

from scripts.setup.bootstrap_tools import download
from scripts.setup.native_materials import CACHE, ENVS, PYTHON, ROOT, SETUP, config, run

REGISTRY = ROOT / 'config/generation'


@lru_cache(maxsize=256)
def cached_archive(url, sha, size):
    return download(url, CACHE / 'registered-sources' / sha, sha, size=size)


def archive(spec):
    return cached_archive(spec['url'], spec['sha256'], spec['size_bytes'])


def public_trajectories():
    from local_platform.generation.maniskill_shared.replay_source import ReplaySource
    from local_platform.generation.libero_registry_prepare import apply_plan, make_plan
    from local_platform.generation.libero_registry_sources import definitions
    from scripts.setup.prepare_maniskill_public_replays import prepare, prepare_profile

    for name in ('official-sources', 'libero-suite-sources'):
        for row in config(REGISTRY / (name + '.json'))['sources']:
            run(PYTHON, SETUP / 'prepare_generation_sources.py', row['id'], '--archive', archive(row))
    for path in sorted((REGISTRY / 'maniskill-replay-profiles').glob('*.json')):
        replay = ReplaySource(path.stem)
        prepare_profile(ROOT, archive(replay.registry()['source']['archive']), replay.prepare)
    by_task = {row['task_id']: row['archive'] for row in config(REGISTRY / 'maniskill-public-replays.json')['sources']}
    for task, spec in by_task.items():
        prepare(ROOT, archive(spec), task)

    # Preserve the existing byte budgets, checkpoints and integrity checks per source.
    journals = ROOT / '.local-data/logs/setup/libero-sources'
    journals.mkdir(parents=True, exist_ok=True)
    for row in definitions():
        plan = make_plan([row['id']], ROOT)
        if plan['sources'][0]['remaining_bytes'] == 0 and plan['sources'][0]['status'] == 'installed':
            continue
        result = apply_plan(plan, journals / (plan['sha256'] + '.json'))
        if result['status'] != 'completed':
            raise RuntimeError(f"LIBERO {row['id']}: {result['status']}")


ROBOCASA_REPLAYS = {'robocasa-sources': 'prepare_robocasa_generation_source.py',
                    'robocasa-registry-sources': 'prepare_robocasa_registry_source.py'}


def robocasa_tasks():
    for path in sorted((REGISTRY / 'robocasa-mimicgen-tasks').glob('*.json')):
        yield config(path)


def robocasa_archives():
    for name in ROBOCASA_REPLAYS:
        for row in config(REGISTRY / (name + '.json'))['sources']:
            archive(row)
    for row in robocasa_tasks():
        archive(row['source'])


def robocasa_trajectories():
    py = ENVS / 'generation-robocasa/bin/python'
    for name, installer in ROBOCASA_REPLAYS.items():
        for row in config(REGISTRY / (name + '.json'))['sources']:
            run(py, SETUP / installer, '--source-id', row['id'], '--archive', archive(row))
    run(ENVS / 'generation-robocasa-mimicgen/bin/python', SETUP / 'prepare_mimicgen_task_inputs.py',
        '--from-installed', '--runtime-root', ROOT)
