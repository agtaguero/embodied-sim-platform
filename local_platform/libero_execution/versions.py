"""LIBERO workbench choices. Saved executions continue to bind their exact registration."""
from .native import checkpoint_suites


def model_versions(service):
    cluster = getattr(service.manager, 'cluster_execution', None)
    config = getattr(getattr(cluster, 'executor', None), 'configuration', None)
    warmups = {}
    if getattr(config, 'evaluation_warmup_seconds', None):
        warmups = {item['id']: item['warmup_idle_seconds'] for item in service.option_models()
                   if item.get('warmup_idle_seconds')}

    versions = {}
    for row in service.manager.models.libero_checkpoints():
        source = row.get('source') or {}
        weights = row.get('weights_sha256')
        version = (row['algorithm'], weights, source.get('repository'), source.get('revision'),
                   row.get('cluster_profile_id'), row.get('cluster_profile_sha256'), row.get('cluster_image_digest'))
        versions.setdefault(version if weights else (row['id'],), []).append(row)

    options = []
    for registrations in versions.values():
        # Current views arrive newest first. A stale re-registration must not
        # hide a qualified registration of the same checkpoint.
        row = max(registrations, key=lambda r: (r['status'] == 'READY', r['status'] == 'VALIDATING'))
        options.append({'id': row['id'], 'name': row['name'], 'algorithm': row['algorithm'],
                        'status': row['status'], 'weights_sha256': row.get('weights_sha256'),
                        'other_ready_ids': [r['id'] for r in registrations
                                            if r['status'] == 'READY' and r['id'] != row['id']],
                        **({'warmup_idle_seconds': warmups[row['id']]} if row['id'] in warmups else {}),
                        'execution_profile': service.profile, 'supported_suites': checkpoint_suites(row['algorithm']),
                        'native_validation_status': 'NOT_VERIFIED',
                        'readiness_scope': 'checkpoint_forward_only_current_identity_checked_at_preflight'})
    return options
