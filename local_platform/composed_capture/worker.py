"""Persistent native view and bounded keyboard control of a verified task instance."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import select
import sys
import time

from local_platform.composed_tasks import worker as task_worker
from local_platform.composed_tasks.contract import validate_task
from local_platform.composed_tasks.runtime import NativePushRuntime, digest
from local_platform.composed_capture.keyboard import KeyboardController
from local_platform.composed_capture.recording import DemonstrationRecorder, MAX_SETTLE_WINDOWS, STABLE_WINDOWS
from local_platform.generation.capture_input import CaptureLimit, worker_packet
from local_platform.native.content import safe_path
from local_platform.native.worker_identity import verify_worker_request
from local_platform.scene_composition import worker as scene_worker

MODULE = 'local_platform.composed_capture.worker'


def _jpeg(rgb):
    jpeg = io.BytesIO()
    rgb.save(jpeg, format='JPEG', quality=85)
    return base64.b64encode(jpeg.getvalue()).decode('ascii')


class ComposedInitialState:
    def __init__(self, payload, package, *, deadline=None):
        import mujoco as mj
        import numpy as np
        from PIL import Image

        if deadline is None:
            deadline = time.monotonic() + payload.get('max_wall_seconds', 300)
        verify_worker_request(payload, MODULE)
        mode = payload.get('mode', 'initial_state')
        if mode not in ('initial_state', 'keyboard_control'):
            raise ValueError('Unknown composed capture mode')
        task, snapshot = payload['task'], payload['snapshot']
        package = Path(package).resolve(strict=True)
        composition = dict(payload['composition'], package_root=str(package))
        composition['nodes'] = [
            dict(node, entrypoint=str(safe_path(package, node['entrypoint'])) if node['entrypoint'] else None)
            for node in composition['nodes']
        ]
        task_data = validate_task(task['data'], composition['scene'])
        if task_data['scene'] != payload['scene']:
            raise ValueError('Saved task and scene reference differ')
        robot = next(node for node in composition['nodes'] if node['node_id'] == task_data['robot_node_id'])
        if not robot['entrypoint'] or robot['asset']['data']['asset_type'] != 'robot':
            raise ValueError('Composed initial state requires the bound file-backed robot')
        # Use the exact compiler and integrator semantics of the sampler.
        model, summary = scene_worker._compose(composition, mj, np)
        overrides = {'integrator': {'composition': int(model.opt.integrator), 'task': 'implicitfast'}}
        summary['model_identity_sha256'] = digest({
            'composition': summary['model_identity_sha256'], 'task_native_option_overrides': overrides})
        model.opt.integrator = mj.mjtIntegrator.mjINT_IMPLICITFAST
        identity = task_worker.runtime_identity()
        self.runtime = NativePushRuntime(mj, np, model, summary, dict(task, data=task_data), identity)
        self.runtime.task_identity = digest(task)
        self.runtime.restore(snapshot)
        state = self.runtime.observation()
        self.controller = KeyboardController(self.runtime) if mode == 'keyboard_control' else None
        self.last_packet = None
        if self.controller:
            rgb = self.controller.image()
        else:
            png = base64.b64decode(task_worker._render(self.runtime), validate=True)
            with Image.open(io.BytesIO(png)) as image:
                rgb = image.convert('RGB')
        if self.runtime.observation() != state:
            raise ValueError('Rendering changed the restored native state')
        camera = mj.mj_id2name(model, mj.mjtObj.mjOBJ_CAMERA, 0) if model.ncam else 'free'
        self.frame = {
            'mode': mode, 'steps': 0, 'physics_steps': 0, 'sequence': 0,
            'state': state, 'frame_jpeg': _jpeg(rgb),
            'source': {'instance': payload['instance'], 'task': scene_worker._ref(task), 'scene': payload['scene'],
                       'snapshot_sha256': snapshot['sha256'], 'model_identity_sha256': summary['model_identity_sha256'],
                       'runtime_identity_sha256': identity['sha256'], 'state_sha256': digest(state),
                       'rgb_sha256': hashlib.sha256(rgb.tobytes()).hexdigest(), 'camera': camera,
                       'rgb_width': rgb.width, 'rgb_height': rgb.height},
        }
        self.recorder = None
        if self.controller:
            self.recorder = DemonstrationRecorder(payload, self.runtime, self.frame['source'], rgb, deadline)
            self.frame.update(control_dt_seconds=self.runtime.dt, control_substeps=self.runtime.p['control_substeps'],
                              robot_object_contact_steps=0, predicate=self.recorder.predicate,
                              buffer_bytes=self.recorder.buffer.nbytes)

    def view(self):
        return self.frame

    def step(self, raw):
        if not self.controller:
            raise ValueError('初态查看仅支持心跳和取消')
        packet = worker_packet(raw, 'local-capture-input.v1')
        if packet == self.last_packet:
            return self.view()
        if packet.sequence != self.frame['sequence'] + 1:
            raise ValueError('控制序列必须连续递增，重复包必须与原包一致')
        if packet.deadman and any(packet.velocity_m_s):
            self._advance(packet)
        self.last_packet, self.frame = packet, dict(self.frame, sequence=packet.sequence)
        return self.view()

    def _advance(self, packet):
        self.recorder.reserve()
        target, contact = self.controller.advance(packet.velocity_m_s if packet else None)
        try:
            state, rgb = self.runtime.observation(), self.controller.image()
            self.recorder.append(packet, target, contact, state, rgb)
            self.frame = dict(self.frame, steps=self.recorder.buffer.steps,
                              physics_steps=self.recorder.buffer.steps * self.frame['control_substeps'],
                              robot_object_contact_steps=self.recorder.contact_steps, predicate=self.recorder.predicate,
                              buffer_bytes=self.recorder.buffer.nbytes, state=state, frame_jpeg=_jpeg(rgb))
        except Exception as exc:
            raise RuntimeError('Native observation failed after advancing physics: ' + str(exc)) from exc

    def finish(self, directory):
        if self.recorder is None:
            raise ValueError('初态查看不能保存示范')
        buffer = self.recorder.buffer
        if buffer.steps == 0:
            reason = 'empty_trajectory'
        elif buffer.max_steps - buffer.steps < STABLE_WINDOWS:
            reason = 'step_budget'
        else:
            reason = 'native_task_failure'
            for _ in range(min(MAX_SETTLE_WINDOWS, buffer.max_steps - buffer.steps)):
                try:
                    self._advance(None)
                except CaptureLimit as exc:
                    if str(exc) != 'byte_budget':
                        raise
                    reason = 'byte_budget'
                    break
                if self.recorder.predicate['consecutive_success_steps'] >= STABLE_WINDOWS:
                    break
        return {**self.view(), **self.recorder.write(directory, reason)}

    def close(self):
        if self.controller:
            self.controller.close()
            self.controller = None
        self.runtime = self.recorder = None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path)
    args = parser.parse_args()

    def reply(value):
        print(json.dumps(value, allow_nan=False), flush=True)

    session = None
    try:
        from local_platform.native.allocated_resources import configure_worker
        with args.spec.open('rb') as stream:
            raw = stream.read(task_worker.MAX_REQUEST_BYTES + 1)
        if len(raw) > task_worker.MAX_REQUEST_BYTES:
            raise ValueError('Composed instance request exceeds 8 MiB')
        payload = json.loads(raw)
        deadline = time.monotonic() + payload['max_wall_seconds']
        package = args.package.resolve(strict=True)
        output = args.output_dir.resolve() if args.output_dir else None
        os.chdir(package)
        configure_worker('egl')
        session = ComposedInitialState(payload, package, deadline=deadline)
        reply({'ok': True, **session.view()})
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([sys.stdin], [], [], min(10., remaining))[0]:
                reply({'ok': False, 'terminal': True,
                       'reason': 'wall_budget' if time.monotonic() >= deadline else 'device_disconnected'})
                break
            line = sys.stdin.readline(4097)
            if not line:
                break
            if len(line) > 4096:
                raise ValueError('Oversized composed capture message')
            try:
                message = json.loads(line)
                if message.get('operation') == 'heartbeat':
                    frame = session.view()
                elif message.get('operation') == 'step':
                    frame = session.step(message['input'])
                elif message.get('operation') == 'finish':
                    if session.recorder is None or output is None:
                        raise ValueError('该会话不能保存示范')
                    try:
                        frame = session.finish(output)
                        if frame['episode_path']:
                            from local_platform.composed_capture.publication import seal_candidate
                            frame.update(seal_candidate(output, frame['episode_path'], payload, session.view()['source'],
                                                        frame['quality'], frame['recording_sha256']))
                    except CaptureLimit:
                        raise
                    except Exception as exc:
                        raise RuntimeError('Native demonstration finalization failed: ' + str(exc)) from exc
                else:
                    raise ValueError('Unknown composed capture operation')
            except CaptureLimit as exc:
                reply({'ok': False, 'terminal': True, 'reason': str(exc)})
                break
            except (KeyError, ValueError) as exc:
                reply({'ok': False, 'reason': str(exc)})
                continue
            reply({'ok': True, **frame})
            if message.get('operation') == 'finish':
                break
    except Exception as exc:
        reply({'ok': False, 'terminal': True, 'reason': str(exc)[:1000]})
    finally:
        if session:
            session.close()


if __name__ == '__main__':
    main()
