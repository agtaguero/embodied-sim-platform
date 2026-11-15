"""Layout migration retires old identities without relabelling native evidence."""
import copy
import hashlib
import sys

import pytest

from local_platform.generation import catalog, native_ppo, provider_registry, worker
from local_platform.generation.native_ppo import assets
from local_platform.runners import maniskill
from tests.generation.runtime_layout_identity_baseline import BASELINE


def test_pre_layout_snapshot_names_its_commit_and_preserves_historical_evidence_bytes():
    assert BASELINE['source_commit'] == '237c4587b81d8e36095c00007a471ac119e7cc9b'
    assert BASELINE['schema_version'] == 'runtime-layout-provider-baseline.v1'
    for name, expected in BASELINE['protected_evidence_sha256'].items():
        assert hashlib.sha256((provider_registry.ROOT / name).read_bytes()).hexdigest() == expected


def test_path_helper_drift_changes_provider_identity_and_rejects_frozen_worker(generation_provider_registry_repository, monkeypatch):
    monkeypatch.setattr(worker, '__file__', str(generation_provider_registry_repository / 'local_platform/generation/worker.py'))
    provider_identity = provider_registry.code_identity('example', generation_provider_registry_repository)
    frozen = {'execution': {'python': sys.executable, 'versions': {}},
              'worker_code_sha256': worker.code_identity()}
    worker.verify_runtime(frozen)
    helper = generation_provider_registry_repository / 'local_platform/runtime_paths.py'
    helper.write_text(helper.read_text() + '\n# changed installation path binding\n')
    assert provider_registry.code_identity('example', generation_provider_registry_repository) != provider_identity
    assert worker.code_identity() != frozen['worker_code_sha256']
    with pytest.raises(ValueError, match='implementation changed; create a new plan'):
        worker.verify_runtime(frozen)


def test_pre_layout_code_evidence_cannot_admit_current_catalog(tmp_path, monkeypatch):
    # All runtime inputs are fixture data; no native model or simulator runs.
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(
        available=True, reason='', python='/fixed/python', source_path='',
        maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, **kwargs: {'fixture': 'unchanged-assets'})
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    current_identity = catalog.code_identity
    prior_code = BASELINE['provider_identities'][native_ppo.PROVIDER]
    monkeypatch.setattr(catalog, 'code_identity', lambda provider: prior_code)

    def row():
        return catalog.get_catalog(recipe_ids=[native_ppo.RECIPE_ID])['items'][0]

    prior = row()
    evidence[native_ppo.RECIPE_ID] = dict(status='passed', accepted_episodes=20,
        identity_sha256=prior['identity_sha256'], provider_code_sha256=prior_code)
    assert row()['available']
    frozen_evidence = copy.deepcopy(evidence)
    monkeypatch.setattr(catalog, 'code_identity', current_identity)
    current = row()
    assert current['execution']['code_sha256'] != prior_code
    assert current['identity_sha256'] != prior['identity_sha256']
    assert not current['available']
    assert current['validation_evidence'] is None
    assert evidence == frozen_evidence
