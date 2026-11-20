from pathlib import Path

import pytest

from local_platform.generation.robocasa_mimicgen_public import binding, lineage


def plan(n):
    task = 'OpenDrawer'
    rows = [dict(hdf5_demo=f'demo_{i}', source_episode=f'episode_{i:06d}') for i in range(n)]
    return dict(recipe=binding.recipe_binding(task), execution=dict(
        official_source={'source': {'task_id': task, 'id': 'official', 'sha256': 'a' * 64}},
        mimicgen_input=dict(selection={'n': n, 'limit': n, 'filter_key': None}, selected_episodes=rows,
                            source_pool_sha256='b' * 64)))


def test_expanded_source_ownership_and_last_stage_label():
    full, small = plan(100), plan(17)
    all_families = lineage.families(full)
    subset = lineage.families(small)
    assert all_families['pool_family'] != subset['pool_family']
    assert all(all_families['source_families'][k] == v for k, v in subset['source_families'].items())
    valid = [f'demo_{i}' for i in range(100) if i != 2]
    provenance = dict(provider=binding.PROVIDER, task_id='OpenDrawer', source_id='official', generation_method='DEMO_AUGMENT', source_sha256='a' * 64, source_pool_sha256='b' * 64,
                      source_selection=full['execution']['mimicgen_input']['selection'],
                      valid_source_demo_keys=valid, excluded_source_demo_keys=['demo_2'],
                      source_demo_inds=[98], source_demo_labels=[98, 98], source_demo_keys=['demo_99'])
    metadata = dict(task_id='OpenDrawer', quality={'steps': 2}, provenance=provenance)
    assert lineage.validate_episode(full, metadata) == all_families['pool_family']
    provenance['source_demo_keys'] = ['demo_98']
    with pytest.raises(ValueError, match='indices'):
        lineage.validate_episode(full, metadata)
    full['execution']['mimicgen_input']['selected_episodes'].reverse()
    with pytest.raises(ValueError, match='release order'):
        lineage.families(full)


@pytest.mark.parametrize('limit', [0, 4, 101, False, 100.5, '10'])
def test_limit_rejects_out_of_range_and_coercions(limit):
    with pytest.raises(ValueError, match='integer'):
        binding.check_limit(limit)


def test_offline_limit_is_scoped_to_one_extended_recipe(tmp_path, monkeypatch):
    import sys
    from local_platform.data_assets.dataset import read_json
    from scripts.setup import set_mimicgen_public_limit as configure

    monkeypatch.setattr(sys, 'argv', ['configure', 'OpenDrawer', '37', '--runtime-root', str(tmp_path)])
    configure.main()
    assert read_json(binding.limit_path(tmp_path, 'OpenDrawer')) == {'source_limit': 37}
    assert not binding.limit_path(tmp_path, 'CloseDrawer').exists()
    assert list(Path(tmp_path).rglob('*.json')) == [binding.limit_path(tmp_path, 'OpenDrawer')]


def test_optional_worker_passes_the_whole_pool_and_records_demo_99(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from local_platform.data_assets.dataset import read_episode
    from local_platform.generation import robocasa_mimicgen_public as public
    from tests.generation import test_robocasa_mimicgen_provider as fake

    fake.install(monkeypatch)
    api = fake.provider._official_api()
    keys = [f'demo_{i}' for i in range(100)]

    def demo_keys(path, *, filter_key, n):
        assert filter_key is None and n == 100
        return keys

    class Generator(api.generator):
        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            # The fixture's generator excludes the first demo.
            index = self.demo_keys.index('demo_99')
            result['src_demo_inds'][-1] = index
            result['src_demo_labels'][-1, 0] = index
            return result

    api.demo_keys, api.generator = demo_keys, Generator
    monkeypatch.setattr(public, '_official_api', lambda: api)
    cfg = fake.config()
    cfg.experiment.source = SimpleNamespace(n=10)
    cfg.values_unlocked = nullcontext
    monkeypatch.setattr(public, '_config', lambda *args: cfg)
    spec = fake.plan()
    spec['recipe'].update(binding.recipe_binding('PickPlaceCounterToSink'))
    execution = spec['execution']
    execution.update(plan(100)['execution'])
    execution['official_source']['source'].update(task_id='PickPlaceCounterToSink', id='official')
    execution['mimicgen_prepared']['demo_keys'] = keys
    execution['mimicgen_runtime']['expected_gripper'] = None
    result = public.generate_prepared(spec, tmp_path, lambda *args, **kwargs: None, 'c' * 64)
    assert cfg.experiment.source.n == 100 and result['accepted_episodes'] == 1
    metadata, _ = read_episode(tmp_path, result['candidates'][0]['episode_path'])
    assert metadata['provenance']['source_demo_keys'][-1] == 'demo_99'
    assert lineage.validate_episode(spec, metadata) == lineage.families(spec)['pool_family']
