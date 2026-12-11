"""Read endpoints never scan arrays, repair bindings or fsync operational state."""
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.data_assets.api import mount_data_assets_api
from local_platform.data_assets.dataset import atomic_json
from local_platform.generation_control.api import mount_generation_api
from tests.data_assets.test_dataset_assets_bridge import published


def test_reads_are_metadata_only_even_if_binding_is_absent(dataset_assets_bridge_services):
    generation, assets, bridge = dataset_assets_bridge_services
    source = published(generation, 'read-only')
    binding = bridge.ensure_published(source)
    changes = assets.repository.db.total_changes
    with patch.object(bridge, '_state', side_effect=AssertionError('whole dataset scan')),\
         patch.object(generation, '_link_dataset', side_effect=AssertionError('GET repair')),\
         patch('local_platform.generation_control.service.atomic_json', side_effect=AssertionError('GET write')):
        assert generation.dataset_view(source['id'])['id'] == source['id']
        version = assets.version(binding['version_id'])
        assert version['verification_scope'] == 'LAST_RECORDED_CHECK'
        assert version['last_checked_at']
        assets.asset(binding['asset_id'])
        assets.list_assets()
        assets.references(binding['version_id'])
    assert assets.repository.db.total_changes == changes


def test_browse_paginates_versions_and_unbound_metadata_without_arrays(dataset_assets_bridge_services):
    generation, assets, bridge = dataset_assets_bridge_services
    for i in range(6):
        manifest = published(generation, 'page-' + str(i), family='family-' + str(i))
        if i != 5:
            bridge.ensure_published(manifest)
    app = FastAPI(); mount_data_assets_api(app, assets)
    changes = assets.repository.db.total_changes
    with patch.object(bridge, '_state', side_effect=AssertionError('scan')), TestClient(app) as client:
        pages = [client.get('/api/data-assets/browse', params={'page': n, 'page_size': 2}).json() for n in (1, 2, 3, 2**63)]
        assert [p['total'] for p in pages] == [6]*4
        assert [len(p['items']) + len(p['datasets']) for p in pages] == [2, 2, 2, 0]
        ids = [v['latest_version']['id'] for p in pages for v in p['items']]
        assert len(set(ids)) == 5
        assert all(not v['latest_version']['descriptor']['files'] for p in pages for v in p['items'])
        assert all('episodes' not in d for p in pages for d in p['datasets'])
        assert client.get('/api/data-assets/browse?query=page-4').json()['total'] == 1
        assert client.get('/api/data-assets/browse?dataset_id=page-5').json()['total'] == 1
        beyond = client.get('/api/data-assets', params={'page': 2**63}).json()
        assert beyond['page'] == 2**63 and beyond['total'] == 5 and beyond['items'] == []
    assert assets.repository.db.total_changes == changes


def test_explicit_association_repairs_operational_binding(dataset_assets_bridge_services):
    generation, assets, bridge = dataset_assets_bridge_services
    manifest = published(generation, 'explicit-repair')
    assert not generation.dataset_view(manifest['id']).get('data_asset_binding')
    asset = bridge.bind_existing({'dataset_id': manifest['id'], 'manifest_sha256': manifest['sha256']})
    assert generation.dataset_view(manifest['id'])['data_asset_binding']['asset_id'] == asset['id']


@pytest.mark.parametrize('invalid', [[], None, 'text', 0, 1.5, False, {}])
def test_damaged_manifest_isolated_from_lists_but_blocks_deletion(dataset_assets_bridge_services, invalid):
    generation, assets, _ = dataset_assets_bridge_services
    published(generation, 'healthy')
    damaged = published(generation, 'damaged')
    path = generation.datasets / 'damaged' / 'manifest.json'
    app = FastAPI()
    mount_data_assets_api(app, assets)
    mount_generation_api(app, generation)
    with TestClient(app) as client:
        def check_lists(expected, invalid_ids):
            page = client.get('/api/data-assets/browse').json()
            assert page['total'] == len(expected)
            sources = client.get('/api/generation-source-datasets?task_id=custom-task').json()
            datasets = client.get('/api/datasets').json()
            for response in (page, sources, datasets):
                assert response['invalid_dataset_ids'] == invalid_ids
            for rows in (page['datasets'], sources['items'], datasets['items']):
                assert {row['id'] for row in rows} == expected

        check_lists({'healthy', 'damaged'}, [])
        atomic_json(path, invalid)
        check_lists({'healthy'}, ['damaged'])
        assert client.get('/api/datasets/damaged').status_code == 409
        assert client.get('/api/datasets/damaged/export-options').status_code == 422
        link = {'dataset_id': 'damaged', 'manifest_sha256': damaged['sha256']}
        assert client.post('/api/data-assets/from-dataset', json=link).status_code == 409
        # The unreadable manifest could reference the healthy dataset.
        for response in (client.get('/api/datasets/healthy/deletion-preview'),
                         client.post('/api/dataset-retention/preview', json={})):
            assert response.status_code == 409 and 'damaged' in response.json()['detail']
            assert str(generation.datasets) not in response.json()['detail']
        atomic_json(path, damaged)
        check_lists({'healthy', 'damaged'}, [])
        assert client.get('/api/datasets/healthy/deletion-preview').status_code == 200


def test_manifest_reader_does_not_hide_unrelated_attribute_errors(tmp_path):
    from local_platform.data_assets.manifest import read_manifest

    with patch('local_platform.data_assets.dataset.read_manifest', side_effect=AttributeError('reader failed')):
        with pytest.raises(AttributeError, match='reader failed'):
            read_manifest(tmp_path)
