"""External session bindings and the shared Linux worker-tree owner."""
from local_platform.native.process_tree import WorkerTree as WorkerTree, unreaped_exit as unreaped_exit

SUPERVISION_SCHEMA = 'external-policy-supervision.v1'
RECEIPT_SCHEMA = 'external-policy-cleanup.v1'


def cleanup_binding(record):
    supervision = record.get('supervision', {})
    if (supervision.get('schema') != SUPERVISION_SCHEMA
            or supervision.get('phase') not in {'prepared', 'start_authorized'}
            or not isinstance(supervision.get('nonce'), str) or len(supervision['nonce']) != 32):
        raise ValueError('Session has no supported durable supervisor identity')
    return {'session_id': record['id'], 'host_epoch': record['host_epoch'],
            'request_sha256': record['request_sha256'], 'nonce': supervision['nonce']}
