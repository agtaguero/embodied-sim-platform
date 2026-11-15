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
        items = self.catalog()['items']
        fields = ('validation_status', 'validation_accepted_episodes', 'validation_target_episodes',
                  'validation_quantity_shortfall', 'validation_note')
        return {'items': [{'id': item['id'], 'task_id': item['task_id'],
                          'available': item.get('available', False), 'reason': item.get('reason'),
                          'backend_id': item['backend_id'], 'capture_backend': item.get('capture_backend', 'portable'),
                          'controls': item.get('controls', capture_catalog.controls('portable')),
                          **{key: item[key] for key in fields if key in item}} for item in items],
                'protocol': PROTOCOL, 'lease_seconds': LEASE_SECONDS,
                'devices': ['keyboard_mouse', 'gamepad', 'external'],
                'external_device_status': 'protocol_available_hardware_not_validated'}


def get_catalog(generation, config=None):
    """Keep native recipe identities and dependency checks from the original gate."""
    value = (capture_catalog.get_catalog(generation) if config is None
             else capture_catalog.get_catalog(generation, config))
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
