"""Opt-in reference factory backed by the existing, real installed VLAPolicy.

Operator-only adapter_config: {vla_key, manifest_path, installation_root?}.
This factory has no synthetic fallback. It checks installed checkpoint bytes and
runs the existing native validation forward before exposing the v2 endpoint.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path


class ReferenceVLAAdapter:
    model_kind = 'external_policy_v2'
    io_profile = 'robot-observation-v1'
    output_profile = 'robot-action-v1'
    action_dim = 7
    action_limit = 1.0
    observation_specs = None

    def __init__(self, private_config, request):
        from local_platform.vla.policy import VLAPolicy
        from local_platform.integration.checkpoint_mapping import CHECKPOINT_PROFILE, mapping_for_benchmark, action_mapping
        self.installation_root = private_config.get('installation_root')
        self.manifest_path = str(Path(private_config['manifest_path']).resolve(strict=True))
        with self._installation():
            self.native = VLAPolicy({'vla_key': private_config['vla_key'], 'manifest_path': private_config['manifest_path']})
        version, descriptor = request['model_version'], request['model_version']['descriptor']
        if (private_config['vla_key'] != descriptor['algorithm']
                or self.native.weights_sha256 != descriptor['weights_sha256']
                or self.native.prediction_horizon != descriptor['prediction_horizon']
                or self.native.execution_horizon != descriptor['execution_horizon']):
            raise ValueError('Installed VLA checkpoint differs from the external release declaration')
        self.manifest = {'id': version['id'], 'descriptor': descriptor, 'release_id': descriptor['release_id']}
        self.manifest_sha256 = version['content_sha256']
        self.weights_sha256 = self.native.weights_sha256
        self.prediction_horizon = self.native.prediction_horizon
        self.execution_horizon = self.native.execution_horizon
        self.bridge = {'checkpoint_profile': CHECKPOINT_PROFILE, 'benchmark_id': 'libero',
                       'robot_id': 'Panda', 'controlled_arm': 'right',
                       'observation_mapping': mapping_for_benchmark('libero', 'Panda', 'right'),
                       'action_mapping': action_mapping()}

    @contextmanager
    def _installation(self):
        # VLAPolicy's existing installation/fixture access is rooted in its
        # module. Redirect only within this isolated worker's synchronous load
        # and validation calls; never rewrite registry records or source files.
        from local_platform.vla import catalog, policy
        original_catalog, original_policy = catalog.ROOT, policy.ROOT
        try:
            if self.installation_root is not None:
                root = Path(self.installation_root).resolve(strict=True)
                catalog.ROOT = policy.ROOT = root
            yield
        finally:
            catalog.ROOT, policy.ROOT = original_catalog, original_policy

    def reset(self, seed):
        self.native.reset(seed)

    def predict_chunk(self, observation, instruction=None):
        from local_platform.integration.checkpoint_mapping import prepare_observation, decode_actions
        if instruction is not None and instruction != observation['instruction']:
            raise ValueError('Instruction differs from the physical observation')
        chunk = self.native.predict_chunk(prepare_observation(observation, self.bridge), observation['instruction'])
        return decode_actions(chunk, observation, self.bridge)

    def validation_report(self):
        with self._installation():
            report = self.native.validation_report()
        return {**report, 'external_model_manifest_sha256': self.manifest_sha256,
                'external_release_id': self.manifest['release_id'],
                'factory': 'local_platform.external_policy.reference:create_adapter',
                'reference_installation': {'root': str(self.installation_root) if self.installation_root else str(Path(__file__).resolve().parents[2]),
                    'manifest_path': self.manifest_path, 'checkpoint_bytes_verified': True, 'source_revision_verified': True},
                'validation_scope': 'Existing real VLA checkpoint byte verification and native fixture forward; no benchmark score'}


def create_adapter(private_config, session_request):
    return ReferenceVLAAdapter(private_config, session_request)
