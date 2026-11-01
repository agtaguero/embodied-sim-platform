"""Bounded passive recording of the existing genuine policy loop."""
import io
import os
from pathlib import Path
import shutil

import numpy as np

from .contract import SCHEMA, encoded, validate_request
from .dataset import MAX_FRAME_BYTES, MAX_MANIFEST_BYTES, file_info, frame_arrays, report, validate_rollout


class RolloutRecorder:
    def __init__(self, request):
        self.request = request
        self.spec = validate_request(request['model_generation'])
        self.substeps = request['resource_binding']['instances'][0]['task']['data']['initialization']['parameters']['control_substeps']
        if type(self.substeps) is not int or not 1 <= self.substeps <= 10000:
            raise ValueError('Invalid frozen native control substeps')
        self.root = Path(request['output_dir'])
        if not self.root.is_absolute() or any(p.is_symlink() for p in (self.root, *self.root.parents)):
            raise ValueError('Rollout output must be an ordinary private directory')
        self.root.mkdir(parents=True, exist_ok=True)
        self.folder = self.root/'rollout'
        self.folder.mkdir()  # An existing attempt, even incomplete, cannot be overwritten.
        self.frames, self.steps = 0, 0
        self.initial_observation = self.final_observation = None
        self.trace = (self.folder/'transitions.jsonl').open('xb')

    def _budget(self, additional, *, reserve_manifest=True):
        used = 0
        for path in self.root.rglob('*'):
            if path.is_symlink():
                raise ValueError('Rollout output contains an unsafe link')
            if path.is_file():
                used += path.stat().st_size
        reserve = MAX_MANIFEST_BYTES if reserve_manifest else 0
        if used+additional+reserve > self.spec['max_storage_bytes']:
            raise ValueError('Model rollout storage budget exhausted')
        if shutil.disk_usage(self.root).free < additional+reserve+self.spec['minimum_free_bytes']:
            raise ValueError('Model rollout free-space budget exhausted')

    def _frame(self, observation, integration_state):
        if self.frames >= self.request['frozen_contract']['max_steps']+1:
            raise ValueError('Model rollout observation count exceeds frozen horizon')
        arrays = frame_arrays(observation, integration_state)
        buffer = io.BytesIO()
        np.savez(buffer, **arrays)
        payload = buffer.getvalue()
        if len(payload) > MAX_FRAME_BYTES:
            raise ValueError('Model rollout frame exceeds bounded size')
        self._budget(len(payload))
        with (self.folder/f'frame-{self.frames:06d}.npz').open('xb') as stream:
            stream.write(payload); stream.flush(); os.fsync(stream.fileno())
        self.frames += 1

    def begin(self, observation, integration_state, physical_observation):
        self._frame(observation, integration_state)
        self.initial_observation = physical_observation

    def transition(self, row, observation, integration_state):
        if row['step'] != self.steps+1:
            raise ValueError('Model rollout transition sequence differs')
        row = dict(row, previous_observation=self.final_observation if self.steps else self.initial_observation)
        payload = encoded(row)+b'\n'
        if len(payload) > 65536:
            raise ValueError('Model rollout transition evidence is too large')
        self._budget(len(payload))
        self.trace.write(payload); self.trace.flush(); os.fsync(self.trace.fileno())
        self.steps += 1
        self._frame(observation, integration_state)
        self.final_observation = row['observation']

    def close(self):
        if not self.trace.closed:
            self.trace.close()

    def finish(self, result):
        self.close()
        episode = result['episodes'][0]
        contract = self.request['frozen_contract']
        complete = (result['execution_status'] == 'completed' and self.steps == episode['steps']
                    and self.frames == self.steps+1 and self.steps > 0)
        success = complete and result['success'] is True and episode['termination'] == 'success'
        failure = complete and result['success'] is False and episode['termination'] == 'time_limit' and self.steps == contract['max_steps']
        complete = success or failure
        value = {key: self.spec[key] for key in ('plan_id', 'attempt_id', 'source_family_id', 'split', 'implementation_sha256')}
        value.update(schema_version=SCHEMA, status='COMPLETE' if complete else 'DIAGNOSTIC',
            outcome='SUCCESS' if success else 'TASK_FAILURE' if failure else 'EXECUTION_ERROR',
            steps=self.steps, frames=self.frames, frozen_contract=contract,
            native_control_substeps=self.substeps,
            image_convention='actual_model_input; 180-degree rotation of native top-left RGB; invert for native-view preview',
            execution_status=result['execution_status'], termination=episode['termination'], error=episode.get('error'),
            model_id=result['provenance']['model_id'], model_manifest_sha256=result['provenance']['model_manifest_sha256'],
            weights_sha256=result['provenance'].get('weights_sha256'), provenance=result['provenance'],
            runtime_identity=result['runtime_identity'],
            instance_version_id=episode['instance_version_id'], snapshot_sha256=episode['initial_snapshot_sha256'],
            contract_sha256=contract['sha256'], policy_seed=contract['policy_seed'],
            initial_observation=self.initial_observation, final_observation=self.final_observation,
            initial_state_frame='rollout/frame-000000.npz' if self.frames else None,
            final_state_frame=f'rollout/frame-{self.frames-1:06d}.npz' if self.frames else None,
            files=[file_info(self.root, p.relative_to(self.root).as_posix(), 'npz' if p.suffix == '.npz' else 'jsonl')
                   for p in sorted(self.folder.iterdir())])
        payload = encoded(value)
        if len(payload) > MAX_MANIFEST_BYTES:
            raise ValueError('Model rollout manifest exceeds bounded size')
        self._budget(len(payload), reserve_manifest=False)
        with (self.folder/'manifest.json').open('xb') as stream:
            stream.write(payload); stream.flush(); os.fsync(stream.fileno())
        return validate_rollout(self.root, require_complete=complete) if complete else report(self.root, value)
