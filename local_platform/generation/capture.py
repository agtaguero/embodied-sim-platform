"""Native human capture sessions with isolated resource-pool leases."""
from __future__ import annotations

import hashlib
from contextlib import nullcontext
import json
import logging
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

from .capture_models import CapturePacket, CaptureRequest, PROTOCOL, parse_packet
from .capture_catalog import get_catalog as capture_catalog, controls
from .capture_identity import code_identity as scoped_identity
from .pickcube_publication import clear_linked_receipt, is_pickcube, journal_publication, recover_publication, verify_recording
from local_platform.data_assets.dataset import atomic_json, publish_dataset, read_episode, read_json, source_fingerprint, write_episode
from local_platform.native.content import canonical
from local_platform.native.serde import now
from .worker import code_identity as worker_code_identity
from local_platform.cluster_execution.session import CaptureResponseUnknown
from local_platform.execution_capacity import CapacityUnavailable
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

ROOT = Path(__file__).resolve().parents[2]
LEASE_SECONDS = 8
TERMINAL = {"saved", "rejected", "cancelled", "expired", "failed", "interrupted"}


def code_identity(recipe=None):
    return scoped_identity((recipe or {}).get("capture_backend", "portable"))


class CaptureService:
    def __init__(self, manager, generation, *, catalog=None, recipe_catalog=None):
        self.manager, self.generation = manager, generation
        self.recipe_catalog = recipe_catalog
        self._local_catalog = catalog or (lambda: capture_catalog(generation.catalog(),
            manager.config() if callable(getattr(manager, "config", None)) else {}))
        self.catalog = self._catalog
        self.catalog_lock = threading.Lock()
        self.cluster_catalog_cache = None
        self.root = Path(manager.directory) / "capture"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.sessions = {}
        self.stop = threading.Event()
        self.thread = None
        self._recovered = False

    def _catalog(self):
        if getattr(self.manager, 'cluster_execution', None) is not None:
            from local_platform.generation.cluster_capture import catalog
            return catalog(self)
        return self._local_catalog()

    def _assert_owner(self):
        self.manager.compute_lock.assert_owner()

    def _assert_current(self, record):
        if not record.get("owned") or record.get("ending"):
            raise RuntimeError("Capture execution capacity has been released or is being reclaimed")
        record["execution_lease"].assert_current()

    def _end_guard(self, record):
        with self.lock:
            return record.setdefault("end_lock", threading.RLock())

    @staticmethod
    def _journal_publication(record, published_index_sha256):
        journal_publication(record["directory"], record["spec"], record["recording_receipt"], published_index_sha256)

    @staticmethod
    def _publication_committed(record, manifest):
        # Called under the same guard as _end: a successful promotion wins the
        # terminal decision before cancellation can report a different outcome.
        record["summary"].update(dataset_id=manifest["id"], quality=record["finish_quality"])
        record["ending"] = ("saved", "operator_finished", False)

    def _recover(self):
        if self._recovered:
            return
        self._assert_owner()
        for path in self.root.glob("cap-*/session.json"):
            saved = read_json(path)
            active = saved.get("status") not in TERMINAL
            if active:
                if saved.get('cluster_attempt_id'):
                    cluster = getattr(self.manager, 'cluster_execution', None)
                    if cluster is None:
                        raise RuntimeError('恢复远程采集需要原集群配置；不能把失联 Pod 当作已回收')
                    cluster.executor.cancel(saved['cluster_attempt_id'])
                    attempt = cluster.executor.wait(saved['cluster_attempt_id'], timeout=30)
                    if not attempt['cleanup_complete']:
                        raise RuntimeError('远程采集尚未确认退出，保留恢复记录')
            handled = False
            if active or saved.get("status") == "saved":
                handled = recover_publication(self, path, saved)
            if active and not handled:
                saved.update(status="interrupted", reason="control_plane_restarted", ended_at=now())
                self._assert_owner()
                atomic_json(path, saved)
            if not saved.get("recovery_directory"):
                self._assert_owner()
                shutil.rmtree(path.parent / "output", ignore_errors=True)
        self._recovered = True

    def start(self):
        with self.lock:
            self._recover()
        if self.thread is None:
            self.thread = threading.Thread(target=self._watch, name="capture-watchdog", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()
        errors = []
        with self.lock:
            records = list(self.sessions.values())
        for record in records:
            if record.get("owned") or record["summary"]["status"] not in TERMINAL:
                try:
                    self._end(record, "interrupted", "control_plane_shutdown")
                except Exception as exc:
                    errors.append(exc)
        if self.thread:
            self.thread.join(timeout=2)
        if errors:
            raise errors[0]

    def options(self):
        catalog = self.catalog()
        items = catalog["items"]
        return {"items": [{"id": r["id"], "task_id": r["task_id"], "available": r.get("available", False),
                           "reason": r.get("reason"), "backend_id": r["backend_id"],
                           "capture_backend": r.get("capture_backend", "portable"),
                           "controls": r.get("controls", controls("portable"))} for r in items],
                "protocol": PROTOCOL, "lease_seconds": LEASE_SECONDS, "checks": catalog.get("checks", []),
                "devices": ["keyboard_mouse", "gamepad", "external"],
                "external_device_status": "protocol_available_hardware_not_validated"}

    def _recipe(self, identifier):
        catalog = (self.recipe_catalog(identifier) if self.recipe_catalog is not None
                   and getattr(self.manager, 'cluster_execution', None) is None else self.catalog())
        recipe = next((r for r in catalog["items"] if r["id"] == identifier), None)
        if not recipe:
            raise HTTPException(422, "该任务尚未登记原生采集控制适配器")
        if not recipe.get("available"):
            raise HTTPException(409, recipe.get("reason") or "采集任务尚未通过当前运行身份验收")
        return json.loads(canonical(recipe))

    def create(self, request):
        request = CaptureRequest.model_validate(request).model_dump()
        if getattr(self.manager, 'cluster_execution', None) is not None:
            from local_platform.generation.cluster_capture import create
            return create(self, request)
        recipe = self._recipe(request["recipe_id"])
        with self.lock:
            self._recover()
            if self.stop.is_set():
                raise HTTPException(409, "采集服务正在停止")
            capture_id, token = "cap-" + uuid.uuid4().hex, secrets.token_urlsafe(32)
            capacity = self.manager.compute_lock
            mode = recipe["resource_mode"]
            if mode not in {"gpu", "cpu_shared"}:
                raise ValueError("Capture recipe must declare its resource mode")
            try:
                lease = capacity.claim("capture", capture_id, mode=mode, timeout=0, workload="execution")
            except CapacityUnavailable as exc:
                raise HTTPException(409, str(exc)) from exc
            if lease is None:
                raise HTTPException(409, "本机计算资源正被占用；请等待当前作业结束后采集")
            directory = self.root / capture_id
            record = {"owned": True, "execution_lease": lease,
                      "process": None, "directory": directory, "responses": queue.Queue(maxsize=4),
                      "last_contact": time.monotonic(), "started": time.monotonic(), "view": {},
                      "summary": {"id": capture_id, "created_at": now(), "status": "starting", "request": request,
                                  "token_sha256": hashlib.sha256(token.encode()).hexdigest(), "steps": 0,
                                  "capture_code_sha256": None,
                                  "execution_capacity": {"mode": lease.mode, "gpu_uuid": lease.gpu_uuid,
                                                         "cpu_slots": lease.cpu_slots, "lease_id": lease.id}}}
            self.sessions[capture_id] = record
        guard = self._end_guard(record)
        try:
            with guard:
                self._assert_current(record)
                directory.mkdir()
                record["summary"]["capture_code_sha256"] = code_identity(recipe)
                spec = {"id": capture_id, "recipe": recipe, "request": request,
                        "capture_code_sha256": record["summary"]["capture_code_sha256"],
                        "worker_code_sha256": worker_code_identity(), "execution": recipe["execution"]}
                record["spec"] = spec
                atomic_json(directory / "spec.json", spec)
                atomic_json(directory / "session.json", record["summary"])
                record["process"] = self._spawn(directory, recipe)
                threading.Thread(target=self._read_responses, args=(record,), daemon=True).start()
            view = self._receive(record, timeout=min(90, request["max_wall_seconds"]))
            with guard:
                self._assert_current(record)
                record["view"] = view
                record["summary"]["status"] = "running"
                record["last_contact"] = time.monotonic()
                atomic_json(directory / "session.json", record["summary"])
                return {**self._public(record), "token": token}
        except Exception:
            self._end(record, "failed", "native_initialization_failed")
            raise

    def _spawn(self, directory, recipe):
        record = self.sessions[directory.name]
        self._assert_current(record)
        lease = record["execution_lease"]
        pass_fds = lease.pass_fds
        env = allowed_environment()
        env.update(MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl",
                   PYTHONPATH=str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""))
        env = lease.child_environment(env)
        # Native libraries may write diagnostics; stderr is never an RPC channel.
        return SupervisedProcess([recipe["execution"]["python"], "-u", "-m", "local_platform.generation.capture_worker",
                                 "--spec", str(directory / "spec.json"), "--output-dir", str(directory / "output")],
                                cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True,
                                parent_pid_env='SIM_PLATFORM_CAPTURE_PARENT_PID',
                                receipt_path=directory / 'process-cleanup.json',
                                started=lambda child: record.__setitem__('process', child),
                                pass_fds=pass_fds)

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

    def _receive(self, record, timeout=10, *, preserve_output=False):
        if preserve_output and is_pickcube(record.get('spec', {})):
            from local_platform.cluster_execution.session import CAPTURE_FINISH_TIMEOUT_SECONDS
            timeout = CAPTURE_FINISH_TIMEOUT_SECONDS
        try:
            result = record["responses"].get(timeout=timeout)
        except queue.Empty as exc:
            self._end(record, "failed", "native_worker_timeout", preserve_output=preserve_output)
            raise HTTPException(504, "原生采集进程响应超时，已停止会话") from exc
        if not result.get("ok"):
            if result.get("terminal"):
                self._end(record, "expired" if result.get("reason") in {"wall_budget", "step_budget", "byte_budget", "device_disconnected"} else "failed", result.get("reason", "native_error"), preserve_output=preserve_output)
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
            command_lock = record.setdefault("command_lock", threading.RLock())
        if operation == "cancel":
            if record["summary"]["status"] not in TERMINAL:
                self._end(record, "cancelled", "operator_cancelled")
            return self._public(record)
        with command_lock:
            record["command_active"] = True
            try:
                if record["summary"]["status"] in TERMINAL:
                    if operation == "cancel":
                        return self._public(record)
                    raise HTTPException(409, "采集会话已结束")
                if operation == "cancel":
                    self._end(record, "cancelled", "operator_cancelled")
                    return self._public(record)
                self._assert_current(record)
                if operation not in {"step", "heartbeat", "finish"}:
                    raise HTTPException(422, "未知采集操作")
                from local_platform.cluster_execution.session import issued_capture_command
                issued = issued_capture_command.get()
                if time.monotonic() - record["last_contact"] > LEASE_SECONDS and not (
                    operation == "finish" and issued and issued.get("recovering_finish")
                ):
                    self._end(record, "expired", "device_disconnected")
                    raise HTTPException(409, "设备连接租约已过期，会话已停止")
                if time.monotonic() - record["started"] > record["summary"]["request"]["max_wall_seconds"]:
                    self._end(record, "expired", "wall_budget")
                    raise HTTPException(409, "采集时间预算已用尽")
                if operation == "step":
                    try:
                        packet = parse_packet(packet)
                        packet.bounded_velocity()
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from exc
                    packet = packet.model_dump(mode="json")
                record["last_contact"] = time.monotonic()
                try:
                    if record.get('remote_capture'):
                        response = record['remote_capture'].command(operation, packet)
                        if operation == 'finish' and response.get('ok') and response.get('episode_path'):
                            with record['remote_capture'].handle.wait(timeout=60) as verified:
                                self._fetch_remote_output(record, verified)
                        record['responses'].put(response)
                    else:
                        record["process"].stdin.write(json.dumps({"operation": operation, "input": packet}) + "\n")
                        record["process"].stdin.flush()
                    result = self._receive(record, preserve_output=operation == "finish")
                    if operation == "finish":
                        with self._end_guard(record):
                            self._assert_current(record)
                            if not result.get("episode_path"):
                                record["summary"]["quality"] = result["quality"]
                                self._end(record, "rejected", "operator_finished")
                                return self._public(record)
                            record["finish_quality"] = result["quality"]
                            if is_pickcube(record.get("spec", {})):
                                record["recording_receipt"] = {key: result[key] for key in
                                    ("quality", "recording_sha256", "episode_sha256")}
                        manifest = self._publish(record, result["episode_path"])
                        self._end(record, "saved", "operator_finished")
                        if record.get("recording_receipt") and manifest:
                            clear_linked_receipt(self.generation, record["directory"], manifest)
                    else:
                        # Cancel can interrupt the worker wait. Once its reply
                        # is accepted, publish the entire view before cleanup.
                        with self._end_guard(record):
                            self._assert_current(record)
                            record["view"] = result
                            record["summary"]["steps"] = result["steps"]
                            return self._public(record)
                    return self._public(record)
                except CaptureResponseUnknown:
                    raise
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
            finally:
                record["command_active"] = False

    def _fetch_remote_output(self, record, verified):
        destination = record['directory'] / 'output'
        if destination.exists():
            verified.verify_tree('capture', destination)
        else:
            verified.copy_tree('capture', destination)

    def _publish(self, record, path):
        self._assert_current(record)
        spec = record["spec"]
        if record.get('remote_capture'):
            from local_platform.generation.cluster_capture import publish
            return publish(self, record, path)
        current = self._recipe(spec["recipe"]["id"])
        if current.get("identity_sha256") != spec["recipe"].get("identity_sha256") or current.get("execution") != spec["recipe"].get("execution"):
            raise HTTPException(409, "任务运行身份已改变，采集结果不能发布")
        output = record["directory"] / "output"
        metadata, arrays = read_episode(output, path, max_bytes=spec["request"]["max_bytes"])
        if metadata["provenance"].get("capture_code_sha256") != code_identity(spec["recipe"]):
            raise HTTPException(409, "采集实现身份已改变")
        fingerprint = source_fingerprint(metadata, arrays)
        evidence = (verify_recording(spec, metadata, arrays, record['recording_receipt'], fingerprint)
                    if is_pickcube(spec) else {})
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
                        "task_id": spec["recipe"]["task_id"], "recipe_id": spec["recipe"]["id"], "generation_id": None,
                        "target_episodes": 1, "split": split, "quality_origin": "native_teleoperation",
                        "format_verified": True, "native_success_verified": True, "device": spec["request"]["device"],
                        "capture_code_sha256": spec["capture_code_sha256"], "execution": spec["recipe"]["execution"], **evidence}
            # The Pod-only normalization helper has no controller session. Real
            # sessions arbitrate publication with cancel/close/watchdog cleanup.
            with self._end_guard(record) if record.get("owned") else nullcontext():
                self._assert_current(record)
                if evidence and record.get("owned"):
                    self._journal_publication(record, read_json(publication / path)["sha256"])
                generation.records.write(generation.root / "source-families.json", families)
                generation.records.write(generation.root / "source-family-aliases.json", aliases)
                manifest = publish_dataset(publication, generation.datasets, manifest, [path], max_bytes=spec["request"]["max_bytes"])
                if record.get("owned"):
                    self._publication_committed(record, manifest)
        if evidence and "summary" in record:
            # Managed asset registration is recoverable after the immutable
            # dataset is visible. The Pod's normalization helper has no asset store.
            generation._link_dataset(manifest)
        return manifest

    @staticmethod
    def _recovery_quality(record, output):
        if record.get("finish_quality") is None:
            return None
        try:
            spec = record["spec"]
            metadata, arrays = read_episode(output, "episodes/capture-episode.json", max_bytes=spec["request"]["max_bytes"])
            if record["finish_quality"] != metadata["quality"]:
                return None
            if is_pickcube(spec):
                verify_recording(spec, metadata, arrays, record["recording_receipt"], source_fingerprint(metadata, arrays))
            return metadata["quality"]
        except (KeyError, TypeError, ValueError, OSError):
            return None

    def _end(self, record, status, reason, *, preserve_output=False):
        # create, HTTP commands, close and watchdog may run on different threads.
        # Keep one explicit lease until both process reclamation and its durable
        # release succeed; retrying a failed end must preserve its first result.
        with self._end_guard(record):
            if not record.get("owned"):
                return
            status, reason, preserve_output = record.setdefault("ending", (status, reason, preserve_output))
            process = record.get("process")
            if process is not None:
                self.manager.terminate(process)
                for stream in (process.stdin, process.stdout):
                    if stream:
                        stream.close()
            lease = record["execution_lease"]
            if not record.get("execution_released"):
                outcome = {"saved": "completed", "rejected": "completed", "cancelled": "cancelled",
                           "expired": "cancelled", "interrupted": "interrupted"}.get(status, "failed")
                # release also fences retries in the service's releasing state;
                # assert_current would incorrectly reject those safe retries.
                lease.release(outcome)
                record["execution_released"] = True
            self._assert_owner()
            summary = dict(record["summary"], status=status, reason=reason, ended_at=now())
            output = record["directory"] / "output"
            if preserve_output and (output / "episodes/capture-episode.json").is_file():
                summary["recovery_directory"] = str(output)
                summary["recovery_note"] = "候选文件已保留。重新发布前须验证身份、来源和数据完整性。"
                quality = self._recovery_quality(record, output)
                summary["recovery_quality_status"] = "verified" if quality is not None else "unverified"
                if quality is not None:
                    summary["quality"] = quality
                else:
                    summary.pop("quality", None)
            atomic_json(record["directory"] / "session.json", summary)
            record["summary"] = summary
            record["owned"] = False
            record.pop("finish_quality", None)
            record["execution_lease"] = None
            if not summary.get("recovery_directory"):
                shutil.rmtree(output, ignore_errors=True)
            record.get("view", {}).pop("frame_jpeg", None)

    def _watch(self):
        while not self.stop.wait(.5):
            with self.lock:
                records = list(self.sessions.values())
            for record in records:
                if record["summary"]["status"] in TERMINAL and not record.get("owned"):
                    continue
                try:
                    if record.get("ending"):
                        self._end(record, *record["ending"][:2], preserve_output=record["ending"][2])
                        continue
                    elapsed = time.monotonic() - record["started"]
                    if elapsed > record["summary"]["request"]["max_wall_seconds"]:
                        self._end(record, "expired", "wall_budget")
                    elif record['summary']['status'] == 'starting':
                        # Local startup is timed by _receive; client heartbeats begin after create returns.
                        if record.get('remote_capture') and time.monotonic() > record['startup_deadline']:
                            self._end(record, 'failed', 'remote_startup_timeout')
                    elif record.get("command_active"):
                        continue
                    elif time.monotonic() - record["last_contact"] > LEASE_SECONDS:
                        self._end(record, "expired", "device_disconnected")
                    elif (record.get('remote_capture') or record["process"]).poll() is not None:
                        self._end(record, "failed", "native_worker_exited")
                except Exception:
                    # A failed kill or inherited child descriptor keeps its
                    # capacity reserved. Leave the handle available to retry.
                    logging.getLogger(__name__).exception("Capture cleanup remains pending: %s", record["summary"]["id"])

def mount_capture_api(app, service):
    @app.get("/api/capture-options")
    def options():
        return service.options()

    durable = getattr(service, "durable_commands", False) is True

    @app.post("/api/capture-sessions", status_code=201)
    def create(request: CaptureRequest, idempotency_key: str | None = Header(default=None)):
        options = {"key": idempotency_key} if durable else {}
        return service.create(request.model_dump(), **options)

    @app.get("/api/capture-sessions/{capture_id}")
    def session(capture_id: str, x_capture_token: str | None = Header(default=None)):
        return service.get(capture_id, x_capture_token)

    @app.post("/api/capture-sessions/{capture_id}/input")
    def step(capture_id: str, packet: CapturePacket, x_capture_token: str | None = Header(default=None),
             idempotency_key: str | None = Header(default=None), x_capture_revision: int | None = Header(default=None)):
        options = {"key": idempotency_key, "expected_revision": x_capture_revision} if durable else {}
        return service.command(capture_id, x_capture_token, "step", packet.model_dump(), **options)

    @app.post("/api/capture-sessions/{capture_id}/{operation}")
    def operation(capture_id: str, operation: str, x_capture_token: str | None = Header(default=None),
                  idempotency_key: str | None = Header(default=None), x_capture_revision: int | None = Header(default=None)):
        options = {"key": idempotency_key, "expected_revision": x_capture_revision} if durable else {}
        return service.command(capture_id, x_capture_token, operation, **options)
