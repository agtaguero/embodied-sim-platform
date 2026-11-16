"""Bounded dataset decoding and PNG encoding inside a CPU task allocation."""
from pathlib import Path
from types import SimpleNamespace


def run_preview(invocation, context):
    from local_platform.generation_control.preview import EpisodePreview
    from local_platform.data_assets.dataset import read_manifest
    operation = invocation.get('operation')
    expected = {'operation', 'directory', 'dataset_id', 'episode_id'}
    if operation == 'frame':
        expected |= {'index', 'field'}
        if (type(invocation['index']) is not int or invocation['index'] < 0
                or not isinstance(invocation['field'], str) or not 1 <= len(invocation['field']) <= 100):
            raise ValueError('Invalid bounded preview frame request')
    if operation not in {'metadata', 'frame'} or set(invocation) != expected:
        raise ValueError('Unknown dataset preview request')
    directory = Path(invocation['directory'])
    manifest = read_manifest(directory)
    if manifest['id'] != invocation['dataset_id']:
        raise ValueError('Dataset preview identity differs')
    def folder(identifier):
        if identifier != manifest['id']:
            raise ValueError('Preview cannot access another dataset')
        return directory
    service = SimpleNamespace(dataset_directory=folder, dataset=lambda identifier: read_manifest(folder(identifier)))
    preview = EpisodePreview(service)
    context.check()
    if operation == 'metadata':
        value = preview.details(invocation['dataset_id'], invocation['episode_id'])
        result = {'status': 'succeeded', 'cleanup_complete': True, 'preview': value}
    else:
        value = preview.frame(invocation['dataset_id'], invocation['episode_id'], invocation['index'], invocation['field'])
        with (context.output / 'preview.png').open('xb') as stream:
            stream.write(value)
        result = {'status': 'succeeded', 'cleanup_complete': True, 'preview_file': 'preview.png'}
    context.check()
    return result
