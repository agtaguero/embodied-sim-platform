"""Fixed CPU export worker; every output stays in its private attempt directory."""
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
import zipfile

from local_platform.data_assets.dataset import atomic_json, read_json, read_manifest
from local_platform.generation.exports import ExportRequest, write_hdf5
from local_platform.native.source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]


def code_identity():
    sources = with_execution_dependencies(ROOT, ['local_platform/generation/export_worker.py'])
    values = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in sources}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def export(request):
    if set(request) != {'directory', 'destination', 'request', 'implementation_sha256', 'lerobot_code_sha256'}:
        raise ValueError('Export worker requires its fixed complete request contract')
    if request['implementation_sha256'] != code_identity():
        raise ValueError('Export implementation differs from its frozen request')
    spec = ExportRequest.model_validate(request['request']).model_dump()
    directory, destination = Path(request['directory']), Path(request['destination'])
    before = read_manifest(directory)['sha256']
    if spec['format'] == 'lerobot_v3':
        if any(spec[key] is not None for key in ('action_key', 'action_low', 'action_high', 'observation_keys')):
            raise ValueError('LeRobot v3 does not accept implicit field or action transformations')
        from local_platform.generation.lerobot_export import write_and_verify
        with tempfile.TemporaryDirectory(prefix='export-', dir=destination.parent) as temporary:
            work = Path(temporary)
            os.environ.update(HF_HUB_OFFLINE='1', HF_DATASETS_OFFLINE='1',
                              HF_HOME=str(work / 'cache'), HF_LEROBOT_HOME=str(work / 'cache'))
            report = write_and_verify(directory, work / 'dataset', expected_code_sha256=request['lerobot_code_sha256'])
            with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
                for path in sorted((work / 'dataset').rglob('*')):
                    if path.is_file() and not path.is_symlink():
                        archive.write(path, path.relative_to(work / 'dataset'))
    else:
        write_hdf5(directory, destination, spec)
        report = None
    if read_manifest(directory)['sha256'] != before or request['implementation_sha256'] != code_identity():
        raise ValueError('Export input or implementation changed during execution')
    return {'dataset_sha256': before, 'report': report}


def main():
    request_path, response_path = map(Path, sys.argv[1:])
    try:
        result = export(read_json(request_path))
        response = {'ok': True, 'result': result}
    except Exception as exc:
        response = {'ok': False, 'error': str(exc)[:1000]}
    atomic_json(response_path, response)
    return 0 if response['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
