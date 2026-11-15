"""A single native simulator capture session, owned by a parent control plane.

Only explicit deadman-enabled packets advance physics. No cached input is
repeated, even if a browser disappears while a key remains pressed.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import io
import json
import os
from pathlib import Path
import select
import signal
import sys
import time

import numpy as np

from .capture_input import worker_packet, CaptureLimit
from local_platform.data_assets.dataset import read_json, write_episode
from .portable import profile
from .portable.task import CONTROL_DT, HOME, ROBOT_ID, TASK_ID, Kinematics, quality, scene, script_targets, task_identity


def verify_capture_runtime(spec):
    from .capture_catalog import code_identity
    from .worker import verify_runtime
    verify_runtime(spec)
    if spec.get("capture_code_sha256") != code_identity(spec.get("recipe", {}).get("capture_backend", "portable")):
        raise ValueError("Capture implementation changed; create a new session")


class CaptureSession:
    def __init__(self, spec, engine=None, kin=None):
        self.spec = spec
        self.settings = scene(spec["request"]["seed"])
        self.kin = kin if kin is not None else Kinematics(self.settings)
        self.target = script_targets(self.settings)[0]
        self.q = self.kin.solve(self.target, HOME, iterations=250)
        if engine is None:
            from .portable.engines import MujocoEngine
            engine = MujocoEngine(self.settings, self.q, rgb=True)
        self.engine = engine
        self.states, self.images = [engine.state()], [engine.image()]
        self.commands, self.targets, self.inputs, self.sequences = [], [], [], []
        self.last_sequence, self.last_input = 0, None
        self.started = time.monotonic()
        self.bytes = sum(v.nbytes for v in self.states[0].values()) + self.images[0].nbytes
        self._budget()

    def _budget(self, additional=0):
        request = self.spec["request"]
        if time.monotonic() - self.started >= request["max_wall_seconds"]:
            raise CaptureLimit("wall_budget")
        if self.bytes + additional > request["max_bytes"]:
            raise CaptureLimit("byte_budget")

    def view(self):
        from PIL import Image
        image = io.BytesIO()
        Image.fromarray(self.images[-1]).save(image, format="JPEG", quality=80)
        return {"steps": len(self.commands), "sequence": self.last_sequence,
                "frame_jpeg": base64.b64encode(image.getvalue()).decode(),
                "state": {key: value.tolist() for key, value in self.states[-1].items()},
                "target_m": self.target.tolist(), "goal_m": self.settings["goal_position_m"],
                "elapsed_seconds": round(time.monotonic() - self.started, 2),
                "buffer_bytes": self.bytes}

    def step(self, raw):
        self.native_execution_started = False
        try:
            return self._step(raw)
        except (ValueError, KeyError) as exc:
            if self.native_execution_started:
                # Native stepping, observation and response preparation may
                # fail after irreversible physics. Never retry that sequence.
                raise RuntimeError("Native capture failed during physics execution: " + str(exc)) from exc
            raise

    def _step(self, raw):
        packet = worker_packet(raw, "local-capture-input.v1")
        velocity = np.asarray(packet.bounded_velocity())
        value = packet.model_dump(mode="json")
        if packet.sequence == self.last_sequence and value == self.last_input:
            return self.view()  # Retry of the most recent packet never repeats physics.
        if packet.sequence != self.last_sequence + 1:
            raise ValueError("控制序列必须连续递增；重复包必须与原包一致")
        self._budget()
        if packet.deadman:
            if len(self.commands) >= self.spec["request"]["max_steps"]:
                raise CaptureLimit("step_budget")
            # Check memory before physics is advanced; retain complete T+1 alignment.
            additional = self.images[-1].nbytes + sum(v.nbytes for v in self.states[-1].values()) + 128
            self._budget(additional)
            target = self.target + velocity * CONTROL_DT
            if np.any(target < [.15, -.4, .025]) or np.any(target > [.75, .4, .5]):
                raise ValueError("目标超出采集工作空间")
            q = self.kin.solve(target, self.q)
            self.native_execution_started = True
            self.engine.step(q)
            state, image = self.engine.state(), self.engine.image()
            if image is None or image.dtype != np.uint8 or image.shape != (120, 160, 3):
                raise RuntimeError("Native RGB capture failed")
            self.q, self.target = q, target
            self.commands.append(q.copy())
            self.targets.append(target.copy())
            self.inputs.append(velocity.copy())
            self.sequences.append(packet.sequence)
            self.states.append(state)
            self.images.append(image)
            self.bytes += additional
        self.last_sequence, self.last_input = packet.sequence, value
        return self.view()

    def finish(self, directory):
        self._budget()
        count = len(self.commands)
        if count == 0:
            raise ValueError("至少采集一个控制步后才能保存")
        measured = {key: np.stack([state[key] for state in self.states]) for key in self.states[0]}
        result = quality(measured, self.settings)
        images = np.stack(self.images)
        result["rgb_valid"] = bool(images.shape == (count + 1, 120, 160, 3) and images.dtype == np.uint8 and images.std() > 1)
        result["accepted"] = bool(result["accepted"] and result["rgb_valid"])
        result.update(steps=count, physics_steps=self.engine.steps, rgb_frames=len(images),
                      render_physics_steps=0, task_spec_sha256=task_identity())
        if not result["accepted"]:
            return {"quality": result, "episode_path": None}
        # Preserve the actual simulator measurements and submitted values. Even
        # tiny float32 command rounding can change subsequent contact dynamics.
        arrays = {("obs__" if key.startswith("joint_") else "state__") + key: value
                  for key, value in measured.items()}
        arrays.update(obs__rgb_overview=images,
                      command__joint_position_target_rad=np.stack(self.commands),
                      command__ee_target_world_m=np.stack(self.targets),
                      command__device_velocity_world_m_s=np.stack(self.inputs),
                      command__device_sequence=np.asarray(self.sequences, dtype=np.int64),
                      rewards=-np.linalg.norm(measured["cube_position_m"][1:, :2] - np.asarray(self.settings["goal_position_m"])[:2], axis=1).astype(np.float32),
                      terminated=np.zeros(count, dtype=bool), truncated=np.zeros(count, dtype=bool),
                      sim_time_ns=np.arange(count + 1, dtype=np.int64) * round(CONTROL_DT * 1e9))
        arrays["terminated"][-1] = True
        recipe = self.spec["recipe"]
        provenance = dict(self.engine.provenance, scene=self.settings, robot_id=ROBOT_ID,
                          backend_id=recipe["backend_id"], control_mode=recipe["control_mode"],
                          task_spec_sha256=task_identity(),
                          method="EXTERNAL_DEVICE_INPUT" if self.spec["request"]["device"] == "external" else "HUMAN_TELEOPERATION",
                          source_kind="native_teleoperation", capture_id=self.spec["id"],
                          device=self.spec["request"]["device"], input_protocol="local-capture-input.v1",
                          capture_code_sha256=self.spec["capture_code_sha256"],
                          recipe_identity_sha256=recipe["identity_sha256"])
        data_profile = profile()
        data_profile["numeric_storage"] = "native measurement and submitted command dtypes preserved; no float32 quantization"
        data_profile["commands"].update(command__device_velocity_world_m_s="device velocity request (m/s), world frame; deadman held",
                                        command__device_sequence="accepted device packet sequence; idle packets may leave gaps")
        metadata = {"task_id": TASK_ID, "profile": data_profile, "provenance": provenance,
                    "quality": result, "split": self.spec["request"]["split"]}
        path = write_episode(directory, "capture-episode", arrays, metadata, max_bytes=self.spec["request"]["max_bytes"])
        return {"quality": result, "episode_path": path}

    def close(self):
        self.engine.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    # Kill the worker if the control plane exits abruptly; closing stdin is also
    # detected. Parent PID check closes the race between fork and prctl.
    parent = os.getppid()
    if sys.platform == "linux":
        if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent or parent == 1:
            raise RuntimeError("Could not bind capture worker lifetime to control service")
    spec = read_json(args.spec)
    capture = None

    def reply(value):
        print(json.dumps(value, allow_nan=False), flush=True)

    try:
        verify_capture_runtime(spec)
        backend = spec["recipe"].get("capture_backend", "portable")
        spec["output_dir"] = str(Path(args.output_dir).resolve())
        if backend == "portable":
            capture = CaptureSession(spec)
        elif backend == "maniskill":
            from .capture_maniskill import ManiSkillCapture
            capture = ManiSkillCapture(spec)
        elif backend == "robotwin":
            from .capture_robotwin import RoboTwinCapture
            capture = RoboTwinCapture(spec)
        else:
            raise ValueError("Unregistered capture backend")
        reply({"ok": True, **capture.view()})
        while True:
            if not select.select([sys.stdin], [], [], 10)[0]:
                reply({"ok": False, "terminal": True, "reason": "device_disconnected"})
                break
            line = sys.stdin.readline(4097)
            if not line:
                break
            if len(line) > 4096:
                raise ValueError("Oversized capture input")
            try:
                message = json.loads(line)
                operation = message.get("operation")
                if operation == "step":
                    result = capture.step(message["input"])
                elif operation == "heartbeat":
                    capture._budget()
                    result = capture.view()
                elif operation == "finish":
                    result = capture.finish(args.output_dir)
                else:
                    raise ValueError("Unknown capture operation")
            except CaptureLimit as exc:
                reply({"ok": False, "terminal": True, "reason": str(exc)})
                break
            except (ValueError, KeyError) as exc:
                reply({"ok": False, "reason": str(exc)})
                continue
            # A successful operation may already have advanced physics. JSON
            # encoding/transport failure is terminal, never an input rejection.
            reply({"ok": True, **result})
            if operation == "finish":
                break
    except Exception as exc:
        reply({"ok": False, "terminal": True, "reason": str(exc)[:1000]})
    finally:
        if capture is not None:
            capture.close()


if __name__ == "__main__":
    main()
