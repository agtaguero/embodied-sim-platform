"""Build the same bounded output descriptors consumed by RemoteWorkerRunner."""
from pathlib import Path

from local_platform.cluster_execution.artifacts import canonical, file_identity, seal_outputs
from local_platform.cluster_execution.runner import VerifiedRemoteResult


def sealed_probe_result(config, attempt, *, status='succeeded', output_files=None, worker_value=None):
    identity = {key: attempt[key] for key in ('scope', 'run_id', 'attempt_id', 'fencing_token', 'pod_uid')}
    relative = Path(*(identity[key] for key in ('scope', 'run_id', 'attempt_id', 'pod_uid')))
    directory = Path(config.controller_output_root) / 'attempts' / identity['attempt_id'] / relative
    directory.mkdir(parents=True)
    value = {'status': status, 'cleanup_complete': True, 'value': {'answer': 42} if worker_value is None else worker_value}
    result_file = directory / 'attempt-result.json'
    result_file.write_bytes(canonical(value))
    (directory / 'result.json').write_bytes(canonical(value['value']))
    for name, contents in (output_files or {}).items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical(contents))
    manifest = seal_outputs(directory, identity, max_bytes=1024**2)
    manifest_file = directory / 'artifact-manifest.json'
    manifest_file.write_bytes(canonical(manifest))
    return {'status': status, 'cleanup_complete': True,
            'output_directory': str(Path(config.output_root) / relative),
            'result_file': {'path': result_file.name, **file_identity(result_file)},
            'artifacts': {'schema': 'sim-platform-artifact-reference.v1', 'path': manifest_file.name,
                          **file_identity(manifest_file), 'manifest_sha256': manifest['sha256'],
                          'file_count': len(manifest['files'])}}


def worker_result(value, *, handle=None, attempt=None, pin=None):
    """Return the controller result type for tests with a simulated worker."""
    return VerifiedRemoteResult(handle, attempt or {}, value, None, {"files": []}, _cache_pin=pin)
