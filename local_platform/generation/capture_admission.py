"""Capture admission policy outside the frozen capture execution identity."""
from __future__ import annotations

from . import capture_catalog
from .acceptance import admission_display_fields, evidence_meets_minimum
from .capture import CaptureService, LEASE_SECONDS
from .capture_models import PROTOCOL
from local_platform.data_assets.dataset import read_json


class AdmissionCaptureService(CaptureService):
    """Project admission facts without changing the frozen native capture class."""

    def options(self):
        # Browsing local controls must not run the strict generation catalog's
        # whole-runtime asset hashes. Declarations authorize only a preflight;
        # CaptureService.create/_recipe still read the fresh admission catalog.
        # Cloud options retain their target image/profile qualification.
        cloud = getattr(self.manager, 'cluster_execution', None) is not None
        items = self.catalog()['items'] if cloud else _local_declarations()
        fields = ('validation_status', 'validation_accepted_episodes', 'validation_target_episodes',
                  'validation_quantity_shortfall', 'validation_note', 'preflight_required')
        return {'items': [{'id': item['id'], 'task_id': item['task_id'],
                          'available': item.get('available', False), 'reason': item.get('reason'),
                          'backend_id': item['backend_id'], 'capture_backend': item.get('capture_backend', 'portable'),
                          'controls': item.get('controls', capture_catalog.controls('portable')),
                          **{key: item[key] for key in fields if key in item}} for item in items],
                'protocol': PROTOCOL, 'lease_seconds': LEASE_SECONDS,
                'devices': ['keyboard_mouse', 'gamepad', 'external'],
                'external_device_status': 'protocol_available_hardware_not_validated'}


def _local_declarations():
    """Public control metadata, with no runtime probes or execution identities."""
    from .catalog import recipe_definitions
    from local_platform.portable.task import TASK_ID

    items = []
    for source, _runtime in recipe_definitions():
        if source.get('method') != 'SCRIPT_PLANNER':
            continue
        if (source.get('provider') == 'maniskill_motionplanning'
                and source.get('task_id') in {'PushCube-v1', 'PickCube-v1'}
                and source.get('robot_id') == 'panda'):
            backend = 'maniskill'
        elif (source.get('provider') == 'robotwin_expert' and source.get('task_id') == 'stack_blocks_two'
                and source.get('robotwin_task_config') == 'clean' and source.get('robot_id') == 'aloha-agilex'):
            backend = 'robotwin'
        else:
            continue
        items.append({'id': source['id'].replace('.script.', '.capture.'),
                      'task_id': source['task_id'], 'backend_id': source['backend_id'],
                      'capture_backend': backend, 'upstream_recipe_id': source['id']})
    items.append({'id': 'portable.panda_push_cube.mujoco.capture.v1', 'task_id': TASK_ID,
                  'backend_id': 'mujoco', 'capture_backend': 'portable'})
    return [dict(item, available=False, validation_status='unverified', preflight_required=True,
                 reason='当前采集依赖与验收尚未实时检查；开始时将重新核验',
                 controls=capture_catalog.controls(item['capture_backend'])) for item in items]


def selected_catalog(identifier, config, *, data_root=None):
    """Apply the normal capture qualification to only the requested binding."""
    from .catalog import get_catalog as generation_catalog

    item = next((row for row in _local_declarations() if row['id'] == identifier), None)
    if item is None:
        return {'items': []}
    if item['capture_backend'] == 'portable':
        return get_catalog({'items': []}, config)
    upstream = generation_catalog(config, recipe_ids=[item['upstream_recipe_id']], data_root=data_root)
    return get_catalog(upstream, config, include_portable=False)


def get_catalog(generation, config=None, *, include_portable=True):
    """Keep native recipe identities and dependency checks from the original gate."""
    if include_portable and config is None:
        value = capture_catalog.get_catalog(generation)
    else:
        value = capture_catalog.get_catalog(generation, config, include_portable=include_portable)
    try:
        saved = read_json(capture_catalog.EVIDENCE)
        evidence = saved.get('recipes', {}) if saved.get('schema_version') == 'capture-capability-evidence.v1' else {}
    except (OSError, ValueError):
        evidence = {}
    for item in value['items']:
        entry = evidence.get(item['id'], {})
        if entry.get('acceptance_policy') is not None:
            verified = (entry.get('identity_sha256') == item['identity_sha256']
                and entry.get('hardware_validated') == [] and evidence_meets_minimum(entry))
            item['available'] = bool(item['dependencies_available'] and verified)
            if item['dependencies_available']:
                item['reason'] = '' if verified else '当前采集身份尚未完成独立原生协议验收'
            item['validation_evidence'] = entry if verified else None
            if verified:
                item.update(admission_display_fields(entry))
        item['validation_status'] = (('validated_partial' if entry.get('status') == 'accepted_partial' else 'validated')
            if item['available'] else 'dependencies_checked' if item['dependencies_available'] else 'missing_runtime')
    return value
