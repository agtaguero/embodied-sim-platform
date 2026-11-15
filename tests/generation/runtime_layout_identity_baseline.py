"""Historical code identities, never replacement native admission evidence.

The small snapshot was derived from Git blobs at the recorded pre-migration
commit using that commit's provider dependency closure and SHA256 algorithm.
No current source is rewritten to impersonate the historical implementation.
"""
import json
from pathlib import Path

from local_platform.generation import provider_registry


BASELINE = json.loads((Path(__file__).parents[1] / 'fixtures/runtime-layout-provider-baseline.json').read_text())
LOCALIZATION = json.loads((provider_registry.ROOT /
    'docs/validation/validation-mimicgen-runtime-localization-20261103.json').read_text())


def retired_provider_identity(provider):
    """Return the preserved historical identity and require its retirement."""
    before_layout = BASELINE['provider_identities'][provider]
    if provider in LOCALIZATION['provider_identities']:
        record = LOCALIZATION['provider_identities'][provider]
        assert before_layout == record['after']
        historical = record['before']
    else:
        historical = before_layout
    assert 'local_platform/runtime_paths.py' in provider_registry.COMMON_SOURCES
    if provider in {'maniskill_native_port_isaacsim', 'maniskill_native_port_mujoco',
                    'robotwin_native_port_isaacsim', 'robotwin_native_port_mujoco',
                    'maniskill_native_augmentation', 'robotwin_native_augmentation', 'maniskill_ycb_geometry',
                    'portable_mujoco', 'portable_isaacsim'}:
        # G2 removes these implementations, while the historical snapshot stays
        # byte-identical. A removed registration cannot admit an old provider.
        path = provider_registry.ROOT / 'local_platform/generation/providers' / (provider + '.json')
        assert not path.exists()
        return historical
    current = provider_registry.code_identity(provider)
    assert current != before_layout
    assert current != historical
    return historical


def assert_retired_provider_identity(provider, expected):
    assert retired_provider_identity(provider) == expected
