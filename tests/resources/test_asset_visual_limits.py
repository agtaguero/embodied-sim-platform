"""Static visual preview limits include allocations made by loader parsing."""
import struct

import pytest

from tests.resources.test_asset_inspection_api import create, glb, route, triangle


@pytest.mark.parametrize('channels, samples', [(1, 2), (2000, 300000)])
def test_animated_glb_is_rejected_before_browser_track_allocation(asset_inspection_api_api, channels, samples):
    client, _, _, _ = asset_inspection_api_api
    document, binary = triangle()
    times = struct.pack('<' + 'f' * samples, *range(samples))
    values = b'\0\0\0' * samples
    document['bufferViews'].extend([
        {'buffer': 0, 'byteOffset': len(binary), 'byteLength': len(times)},
        {'buffer': 0, 'byteOffset': len(binary) + len(times), 'byteLength': len(values)},
    ])
    binary += times + values
    document['buffers'][0]['byteLength'] = len(binary)
    document['accessors'].extend([
        {'bufferView': 1, 'componentType': 5126, 'count': samples, 'type': 'SCALAR',
         'min': [0], 'max': [samples - 1]},
        {'bufferView': 2, 'componentType': 5121, 'normalized': True, 'count': samples, 'type': 'VEC3'},
    ])
    document['animations'] = [{
        'samplers': [{'input': 1, 'output': 2}],
        'channels': [{'sampler': 0, 'target': {'node': 0, 'path': 'translation'}} for _ in range(channels)],
    }]
    # The large case stays below the file/unique accessor budgets but would
    # create 2000 Float32 tracks (~7.2 GB) from one normalized VEC3 accessor.
    assert sum(accessor['count'] for accessor in document['accessors']) < 1000000
    record = create(client, glb(document, binary), 'glb', 'animated.glb')
    response = client.get(route(record) + '/visual-bundle')
    assert response.status_code == 422
    assert '不接受动画' in response.json()['detail']
    assert client.get(route(record)).json()['items'] == []


def test_static_glb_remains_available_and_declares_animation_boundary(asset_inspection_api_api):
    client, _, _, _ = asset_inspection_api_api
    document, binary = triangle()
    record = create(client, glb(document, binary), 'glb', 'static.glb')
    response = client.get(route(record) + '/visual-bundle')
    assert response.status_code == 200
    assert any('不接受含动画' in text for text in response.json()['limitations'])
