"""Persistent read-only native view of a verified composed task instance."""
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
from local_platform.native.content import safe_path
from local_platform.native.worker_identity import verify_worker_request
from local_platform.scene_composition import worker as scene_worker

MODULE = 'local_platform.composed_capture.worker'


class ComposedInitialState:
    def __init__(self, payload, package):
        import mujoco as mj
        import numpy as np
        from PIL import Image

        verify_worker_request(payload, MODULE)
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
        png = base64.b64decode(task_worker._render(self.runtime), validate=True)
        with Image.open(io.BytesIO(png)) as image:
            rgb = image.convert('RGB')
            jpeg = io.BytesIO()
            rgb.save(jpeg, format='JPEG', quality=85)
        if self.runtime.observation() != state:
            raise ValueError('Rendering changed the restored native state')
        camera = mj.mj_id2name(model, mj.mjtObj.mjOBJ_CAMERA, 0) if model.ncam else 'free'
        self.frame = {
            'mode': 'initial_state', 'steps': 0, 'physics_steps': 0, 'sequence': 0,
            'state': state, 'frame_jpeg': base64.b64encode(jpeg.getvalue()).decode('ascii'),
            'source': {'instance': payload['instance'], 'task': scene_worker._ref(task), 'scene': payload['scene'],
                       'snapshot_sha256': snapshot['sha256'], 'model_identity_sha256': summary['model_identity_sha256'],
                       'runtime_identity_sha256': identity['sha256'], 'state_sha256': digest(state),
                       'rgb_sha256': hashlib.sha256(rgb.tobytes()).hexdigest(), 'camera': camera,
                       'rgb_width': rgb.width, 'rgb_height': rgb.height},
        }

    def view(self):
        return self.frame

    def close(self):
        self.runtime = None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--package', type=Path, required=True)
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
        os.chdir(package)
        configure_worker('egl')
        session = ComposedInitialState(payload, package)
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
                raise ValueError('Oversized initial state message')
            if json.loads(line).get('operation') != 'heartbeat':
                reply({'ok': False, 'reason': '初态查看仅支持心跳和取消'})
                continue
            reply({'ok': True, **session.view()})
    except Exception as exc:
        reply({'ok': False, 'terminal': True, 'reason': str(exc)[:1000]})
    finally:
        if session:
            session.close()


if __name__ == '__main__':
    main()
