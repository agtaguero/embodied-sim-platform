"""CPU-only capture dataset validation and normalization in private Pod storage."""
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace


def run_publication(invocation, context):
    from local_platform.generation.capture import CaptureService, code_identity
    from local_platform.generation_control.records import GenerationRecords
    from local_platform.generation_control.service import GenerationService
    from local_platform.data_assets.dataset import read_json
    from local_platform.cluster_execution.pod import read_frozen_document
    if set(invocation) != {'document', 'capture_directory'}:
        raise ValueError('Capture publication requires its sealed candidate and frozen metadata')
    value = read_frozen_document(invocation['document'], context, 'cluster-capture-publication.v1')
    spec = value['spec']
    if spec.get('schema') != 'cluster-capture-spec.v1' or code_identity(spec['recipe']) != spec['capture_code_sha256']:
        raise ValueError('Capture publication image does not match the frozen capture implementation')
    context.check()
    directory, root = context.output / 'capture', context.output / 'lineage'
    directory.mkdir(); root.mkdir()
    shutil.copytree(Path(invocation['capture_directory']), directory / 'output', symlinks=False)
    generation = SimpleNamespace(root=root, records=GenerationRecords(root), datasets=context.output / 'datasets', lock=threading.RLock(),
        _families=lambda: dict(value['families']), _family_aliases=lambda: dict(value['aliases']))
    generation._merge_families = lambda additions: GenerationService._merge_families(generation, additions)
    generation._merge_aliases = lambda additions: GenerationService._merge_aliases(generation, additions)
    service = CaptureService.__new__(CaptureService)
    service.generation = generation
    service._assert_current = lambda _: context.check()
    service._recipe = lambda _: spec['recipe']
    record = {'spec': spec, 'directory': directory, 'recording_receipt': value.get('recording_receipt')}
    manifest = service._publish(record, value['episode_path'])
    context.check()
    return {'status': 'succeeded', 'cleanup_complete': True, 'manifest': manifest,
        'families': read_json(root / 'source-families.json'), 'aliases': read_json(root / 'source-family-aliases.json'),
        'capture_attempt_id': value['capture_attempt_id'], 'capture_artifacts_sha256': value['capture_artifacts_sha256'],
        'dataset_prefix': 'datasets/' + manifest['id']}
