"""Native human capture sessions, with a lease and exclusive compute ownership."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid

from fastapi import Header, HTTPException

from .capture_models import CaptureInput, CaptureRequest, PROTOCOL
from .dataset import atomic_json, canonical, digest, publish_dataset, read_episode, read_json, source_fingerprint, write_episode
from .portable.task import TASK_ID
from .service import now
from .worker import code_identity as worker_code_identity

ROOT = Path(__file__).resolve().parents[2]
LEASE_SECONDS = 8
TERMINAL = {"saved", "rejected", "cancelled", "expired", "failed", "interrupted"}


def code_identity():
    base = Path(__file__).parent
    return digest({name: hashlib.sha256((base / name).read_bytes()).hexdigest()
                   for name in ("capture.py", "capture_models.py", "capture_worker.py")})


class CaptureService:
    def __init__(self, manager, generation):
        self.manager, self.generation = manager, generation
        self.root = Path(manager.directory) / "capture"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.sessions = {}
        self.stop = threading.Event()
        self.thread = None
        for path in self.root.glob("cap-*/session.json"):
            saved = read_json(path)
            if saved.get("status") not in TERMINAL:
                saved.update(status="interrupted", reason="control_plane_restarted", ended_at=now())
                atomic_json(path, saved)
            if not saved.get("recovery_directory"):
                shutil.rmtree(path.parent / "output", ignore_errors=True)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._watch, name="capture-watchdog", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()
        with self.lock:
            for record in self.sessions.values():
                if record["summary"]["status"] not in TERMINAL:
                    self._end(record, "interrupted", "control_plane_shutdown")
        if self.thread:
            self.thread.join(timeout=2)

    def options(self):
        items = [recipe for recipe in self.generation.catalog()["items"]
                 if recipe.get("provider") == "portable_mujoco" and recipe.get("task_id") == TASK_ID
                 and recipe.get("method") == "SCRIPT_PLANNER"]
        return {"items": [{"id": r["id"], "task_id": r["task_id"], "available": r.get("available", False),
                           "reason": r.get("reason"), "backend_id": r["backend_id"]} for r in items],
                "protocol": PROTOCOL, "lease_seconds": LEASE_SECONDS,
                "devices": ["keyboard_mouse", "gamepad", "external"],
                "external_device_status": "protocol_available_hardware_not_validated",
                "world_frame": "right-handed Z-up, robot base origin, metres",
                "velocity_limits_m_s": {"per_axis": .1, "norm": .15}, "control_dt_seconds": .05}

    def _recipe(self, identifier):
        recipe = next((r for r in self.generation.catalog()["items"] if r["id"] == identifier), None)
        if not recipe or recipe.get("provider") != "portable_mujoco" or recipe.get("task_id") != TASK_ID or recipe.get("method") != "SCRIPT_PLANNER":
            raise HTTPException(422, "采集目前仅支持独立 Portable Panda 的 MuJoCo 配方")
        if not recipe.get("available"):
            raise HTTPException(409, recipe.get("reason") or "原生任务配方尚未通过当前运行身份验收")
        return json.loads(canonical(recipe))

    def create(self, request):
        request = CaptureRequest.model_validate(request).model_dump()
        with self.lock:
            recipe = self._recipe(request["recipe_id"])
            if not self.manager.compute_lock.acquire(blocking=False):
                raise HTTPException(409, "本机计算资源正被占用；请等待当前作业结束后采集")
            capture_id, token = "cap-" + uuid.uuid4().hex, secrets.token_urlsafe(32)
            directory = self.root / capture_id
            record = {"owned": True, "process": None, "directory": directory, "responses": queue.Queue(maxsize=4),
                      "last_contact": time.monotonic(), "started": time.monotonic(), "view": {},
                      "summary": {"id": capture_id, "created_at": now(), "status": "starting", "request": request,
                                  "token_sha256": hashlib.sha256(token.encode()).hexdigest(), "steps": 0,
                                  "capture_code_sha256": code_identity()}}
            self.sessions[capture_id] = record
            try:
                directory.mkdir()
                spec = {"id": capture_id, "recipe": recipe, "request": request,
                        "capture_code_sha256": record["summary"]["capture_code_sha256"],
                        "worker_code_sha256": worker_code_identity(), "execution": recipe["execution"]}
                record["spec"] = spec
                atomic_json(directory / "spec.json", spec)
                atomic_json(directory / "session.json", record["summary"])
                record["process"] = self._spawn(directory, recipe)
                threading.Thread(target=self._read_responses, args=(record,), daemon=True).start()
                record["view"] = self._receive(record, timeout=30)
                record["summary"]["status"] = "running"
                record["last_contact"] = time.monotonic()
                atomic_json(directory / "session.json", record["summary"])
                return {**self._public(record), "token": token}
            except Exception:
                self._end(record, "failed", "native_initialization_failed")
                raise

    def _spawn(self, directory, recipe):
        env = os.environ.copy()
        env.update(MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
                   PYTHONPATH=str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""))
        # Native libraries may write diagnostics; stderr is never an RPC channel.
        return subprocess.Popen([recipe["execution"]["python"], "-u", "-m", "local_platform.generation.capture_worker",
                                 "--spec", str(directory / "spec.json"), "--output-dir", str(directory / "output")],
                                cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True)

    def _read_responses(self, record):
        process = record["process"]
        try:
            while True:
                line = process.stdout.readline(256 * 1024 + 1)
                if not line:
                    break
                if len(line) > 256 * 1024:
                    raise ValueError("Native response exceeds budget")
                try:
                    result = json.loads(line)
                except ValueError:
                    continue
                record["responses"].put(result, timeout=2)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            try:
                record["responses"].put({"ok": False, "terminal": True, "reason": "native_worker_exited"}, timeout=1)
            except queue.Full:
                pass

    def _receive(self, record, timeout=10):
        try:
            result = record["responses"].get(timeout=timeout)
        except queue.Empty as exc:
            self._end(record, "failed", "native_worker_timeout")
            raise HTTPException(504, "原生采集进程响应超时，已停止会话") from exc
        if not result.get("ok"):
            if result.get("terminal"):
                self._end(record, "expired" if result.get("reason") in {"wall_budget", "step_budget", "byte_budget", "device_disconnected"} else "failed", result.get("reason", "native_error"))
            raise HTTPException(409 if result.get("terminal") else 422, result.get("reason", "原生采集失败"))
        return {key: value for key, value in result.items() if key != "ok"}

    def _record(self, capture_id, token):
        if not re.fullmatch(r"cap-[0-9a-f]{32}", capture_id):
            raise HTTPException(404, "采集会话不存在")
        record = self.sessions.get(capture_id)
        if record is None:
            path = self.root / capture_id / "session.json"
            if not path.is_file():
                raise HTTPException(404, "采集会话不存在")
            record = {"summary": read_json(path), "view": {}}
        supplied = hashlib.sha256((token or "").encode()).hexdigest()
        if not secrets.compare_digest(supplied, record["summary"]["token_sha256"]):
            raise HTTPException(403, "采集会话凭证不匹配")
        return record

    def _public(self, record):
        summary = {k: v for k, v in record["summary"].items() if k != "token_sha256"}
        return {**summary, **record.get("view", {}), "lease_seconds": LEASE_SECONDS}

    def get(self, capture_id, token):
        with self.lock:
            return self._public(self._record(capture_id, token))

    def command(self, capture_id, token, operation, packet=None):
        with self.lock:
            record = self._record(capture_id, token)
            if record["summary"]["status"] in TERMINAL:
                if operation == "cancel":
                    return self._public(record)
                raise HTTPException(409, "采集会话已结束")
            if operation == "cancel":
                self._end(record, "cancelled", "operator_cancelled")
                return self._public(record)
            if operation not in {"step", "heartbeat", "finish"}:
                raise HTTPException(422, "未知采集操作")
            if time.monotonic() - record["last_contact"] > LEASE_SECONDS:
                self._end(record, "expired", "device_disconnected")
                raise HTTPException(409, "设备连接租约已过期，会话已停止")
            if time.monotonic() - record["started"] > record["summary"]["request"]["max_wall_seconds"]:
                self._end(record, "expired", "wall_budget")
                raise HTTPException(409, "采集时间预算已用尽")
            if operation == "step":
                packet = CaptureInput.model_validate(packet)
                try:
                    packet.bounded_velocity()
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                packet = packet.model_dump(mode="json")
            record["last_contact"] = time.monotonic()
            try:
                record["process"].stdin.write(json.dumps({"operation": operation, "input": packet}) + "\n")
                record["process"].stdin.flush()
                result = self._receive(record)
                if operation == "finish":
                    if result.get("episode_path"):
                        record["summary"]["dataset_id"] = self._publish(record, result["episode_path"])["id"]
                    record["summary"]["quality"] = result["quality"]
                    self._end(record, "saved" if result.get("episode_path") else "rejected", "operator_finished")
                else:
                    record["view"] = result
                    record["summary"]["steps"] = result["steps"]
                return self._public(record)
            except HTTPException:
                # Recoverable input errors leave the native process responsive;
                # finish failures cannot keep an exited worker owning compute.
                if operation == "finish" and record["summary"]["status"] not in TERMINAL:
                    self._end(record, "failed", "publication_failed", preserve_output=True)
                raise
            except Exception as exc:
                self._end(record, "failed", "publication_failed" if operation == "finish" else "native_capture_failed",
                          preserve_output=operation == "finish")
                raise HTTPException(500, "采集已停止：" + str(exc)[:300]) from exc

    def _publish(self, record, path):
        spec = record["spec"]
        current = self._recipe(spec["recipe"]["id"])
        if current.get("identity_sha256") != spec["recipe"].get("identity_sha256") or current.get("execution") != spec["recipe"].get("execution"):
            raise HTTPException(409, "任务运行身份已改变，采集结果不能发布")
        output = record["directory"] / "output"
        metadata, arrays = read_episode(output, path, max_bytes=spec["request"]["max_bytes"])
        if metadata["provenance"].get("capture_code_sha256") != code_identity():
            raise HTTPException(409, "采集实现身份已改变")
        fingerprint = source_fingerprint(metadata, arrays)
        generation = self.generation
        with generation.lock:
            aliases = generation._family_aliases()
            family = aliases.get(fingerprint, "source-" + fingerprint)
            aliases[fingerprint] = family
            split = spec["request"]["split"]
            families = generation._merge_families({family: split, "source-" + fingerprint: split})
            aliases = generation._merge_aliases(aliases)
            metadata.update(source_family_id=family)
            publication = output / "publication"
            path = write_episode(publication, "capture-episode", arrays, metadata, max_bytes=spec["request"]["max_bytes"])
            manifest = {"id": "dataset-" + spec["id"], "capture_id": spec["id"], "created_at": now(), "status": "READY",
                        "task_id": TASK_ID, "recipe_id": spec["recipe"]["id"], "generation_id": None,
                        "target_episodes": 1, "split": split, "quality_origin": "native_teleoperation",
                        "format_verified": True, "native_success_verified": True, "device": spec["request"]["device"],
                        "capture_code_sha256": spec["capture_code_sha256"], "execution": spec["recipe"]["execution"]}
            atomic_json(generation.root / "source-families.json", families)
            atomic_json(generation.root / "source-family-aliases.json", aliases)
            return publish_dataset(publication, generation.datasets, manifest, [path], max_bytes=spec["request"]["max_bytes"])

    def _end(self, record, status, reason, *, preserve_output=False):
        process = record.get("process")
        if process is not None:
            self.manager.terminate(process)
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()
        if record.get("owned"):
            record["owned"] = False
            self.manager.compute_lock.release()
        record["summary"].update(status=status, reason=reason, ended_at=now())
        output = record["directory"] / "output"
        if preserve_output and (output / "episodes/capture-episode.json").is_file():
            record["summary"]["recovery_directory"] = str(output)
            record["summary"]["recovery_note"] = "完整候选已保留；修复发布失败原因后仍需重新执行身份、来源和数据完整性校验"
        atomic_json(record["directory"] / "session.json", record["summary"])
        if not record["summary"].get("recovery_directory"):
            shutil.rmtree(output, ignore_errors=True)
        record.get("view", {}).pop("frame_jpeg", None)

    def _watch(self):
        while not self.stop.wait(.5):
            with self.lock:
                for record in self.sessions.values():
                    if record["summary"]["status"] in TERMINAL:
                        continue
                    elapsed = time.monotonic() - record["started"]
                    if elapsed > record["summary"]["request"]["max_wall_seconds"]:
                        self._end(record, "expired", "wall_budget")
                    elif time.monotonic() - record["last_contact"] > LEASE_SECONDS:
                        self._end(record, "expired", "device_disconnected")
                    elif record["process"].poll() is not None:
                        self._end(record, "failed", "native_worker_exited")


def mount_capture_api(app, service):
    @app.get("/api/capture-options")
    def options():
        return service.options()

    @app.post("/api/capture-sessions", status_code=201)
    def create(request: CaptureRequest):
        return service.create(request.model_dump())

    @app.get("/api/capture-sessions/{capture_id}")
    def session(capture_id: str, x_capture_token: str | None = Header(default=None)):
        return service.get(capture_id, x_capture_token)

    @app.post("/api/capture-sessions/{capture_id}/input")
    def step(capture_id: str, packet: CaptureInput, x_capture_token: str | None = Header(default=None)):
        return service.command(capture_id, x_capture_token, "step", packet.model_dump())

    @app.post("/api/capture-sessions/{capture_id}/{operation}")
    def operation(capture_id: str, operation: str, x_capture_token: str | None = Header(default=None)):
        return service.command(capture_id, x_capture_token, operation)
