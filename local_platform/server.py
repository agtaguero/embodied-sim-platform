"""Local-only control plane. Native simulators run in separate subprocesses."""
from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import runtimes
from .benchmark_catalog import ACTIVE_BENCHMARKS, RETIRED_BENCHMARKS, manifest_digest
from .media_api import MAX_PREVIEW_BYTES, VIDEO_NAME, artifact_path, read_manifest
from .model_control import ModelControl, atomic_json, bounded_json, digest

ROOT = Path(__file__).resolve().parents[1]
WORKER_SCRIPT = ROOT / "local_platform" / "worker.py"
TERMINAL = {"succeeded", "failed", "cancelled"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    benchmark_id: str = Field(min_length=1, max_length=100)
    task_id: str = Field(min_length=1, max_length=240)
    backend_id: str = Field(min_length=1, max_length=100)
    policy_id: str = "random"
    episodes: int = Field(default=3, ge=1, le=50)
    max_steps: int = Field(default=200, ge=1, le=20000)
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    max_wall_seconds: int = Field(default=600, ge=10, le=7200)
    capture_mode: Literal["none", "preview", "video"] = "none"
    purpose: Literal["environment_smoke_test", "model_evaluation"] = "environment_smoke_test"
    model_id: str | None = None
    init_state_index: int = Field(default=0, ge=0, le=49)
    robot_id: str | None = Field(default=None, max_length=100)
    control_mode: str | None = Field(default=None, max_length=100)
    observation_mode: str | None = Field(default=None, max_length=100)
    simulation_backend: Literal["physx_cpu", "physx_cuda"] = "physx_cpu"
    robotwin_task_config: Literal["clean", "randomized"] = "clean"
    dataset_split: Literal["pretrain", "target"] = "target"
    simpler_preset: str | None = Field(default=None, min_length=1, max_length=240)


class BatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    benchmark_id: str = Field(min_length=1, max_length=100)
    suite: str | None = Field(default=None, max_length=100)
    task_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    episodes: int = Field(default=1, ge=1, le=50)
    max_steps: int | None = Field(default=None, ge=1, le=20000)
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    policy_id: Literal["random", "zero"] = "random"
    capture_mode: Literal["none", "preview", "video"] = "none"
    max_wall_seconds: int = Field(default=600, ge=10, le=7200)
    init_state_index: int = Field(default=0, ge=0, le=49)
    robot_id: str | None = Field(default=None, max_length=100)
    control_mode: str | None = Field(default=None, max_length=100)
    observation_mode: str | None = Field(default=None, max_length=100)
    simulation_backend: Literal["physx_cpu", "physx_cuda"] = "physx_cpu"
    robotwin_task_config: Literal["clean", "randomized"] = "clean"
    dataset_split: Literal["pretrain", "target"] = "target"
    simpler_preset: str | None = Field(default=None, min_length=1, max_length=240)


class RuntimeSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    python: str = ""
    source_path: str = ""


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runtimes: dict[str, RuntimeSetting]


class EpisodeResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    episode: int = Field(ge=1)
    seed: int | None = None
    reward: float
    steps: int = Field(ge=0)
    success: bool | None
    terminated: bool
    truncated: bool


class ResultProvenance(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    benchmark: str
    task: str
    backend: str
    policy: str
    seed: int
    versions: dict[str, str | None]
    python: str
    executable: str
    is_mock: Literal[False]
    eligible_for_comparison: bool


class WorkerResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    validation_kind: Literal["environment_smoke_test", "model_evaluation"]
    episodes: list[EpisodeResult]
    provenance: ResultProvenance
    summary: dict[str, Any]
    trajectory: list[dict[str, Any]]


def result_packages(spec: dict) -> tuple[str, ...]:
    if spec["benchmark_id"] == "physics-lab":
        return ("mujoco",) if spec["backend_id"] == "mujoco" else ("isaacsim",)
    return {
        "classic-control": ("gymnasium",),
        "mujoco": ("gymnasium", "mujoco"),
        "robosuite": ("robosuite", "mujoco"),
        "maniskill": ("mani-skill", "sapien", "torch", "gymnasium"),
        "libero": ("libero", "mujoco"),
        "robocasa": ("robocasa", "robosuite", "mujoco"),
        "robotwin": ("sapien", "torch", "mplib", "nvidia-curobo"),
        "simpler": ("sapien", "gymnasium"),
        "isaaclab": ("isaacsim", "isaaclab", "isaaclab-tasks", "isaaclab-newton", "isaaclab-physx", "newton", "warp-lang"),
    }[spec["benchmark_id"]]


def freeze_execution_binding(spec: dict, backend: dict) -> dict:
    """Keep the venv pathname: resolving its symlink would select system Python."""
    executable = backend.get("python")
    versions = backend.get("versions")
    if not executable or not Path(executable).is_absolute() or not os.access(executable, os.X_OK):
        raise HTTPException(409, "选定运行时没有可执行的 Python 绝对路径")
    if not backend.get("runtime_id") or not backend.get("python_version") or not isinstance(versions, dict):
        raise HTTPException(409, "选定运行时缺少身份或版本信息，请刷新环境检测")
    if any(not isinstance(version, str) or not version for version in versions.values()):
        raise HTTPException(409, "运行时包版本信息无效")
    if any(not versions.get(package) for package in result_packages(spec)):
        raise HTTPException(409, "选定运行时缺少任务所需的精确包版本")
    return {
        "runtime_id": backend["runtime_id"], "python": executable,
        "python_version": backend["python_version"], "versions": dict(versions),
        **({"source_path": backend["source_path"]} if backend.get("source_path") else {}),
        **({"task_manifest_sha256": backend["manifest_sha256"]} if backend.get("manifest_sha256") else {}),
    }


def integration_runner_identity() -> str:
    """Freeze the local observation/control bridge alongside the native runtime."""
    paths = [ROOT / "local_platform" / name for name in ("worker.py", "media.py", "evaluation_limits.py", "benchmark_rpc.py")]
    for folder in ("benchmarks", "runners", "integration"):
        paths.extend(sorted((ROOT / "local_platform" / folder).rglob("*.py")))
    return hashlib.sha256(encode({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                                  for path in paths}).encode()).hexdigest()


def verify_execution_binding(binding: dict, expected_versions: dict, env: dict) -> None:
    """Inspect metadata in the frozen interpreter; never select another runtime."""
    if binding.get("integration_runner_sha256") and binding["integration_runner_sha256"] != integration_runner_identity():
        raise RuntimeError("冻结的环境适配代码已改变，请重新创建评测计划")
    script = """import importlib.metadata as m,json,sys
versions={}
for package in json.loads(sys.argv[1]):
 try: versions[package]=m.version(package)
 except m.PackageNotFoundError: versions[package]=None
print(json.dumps({'python':sys.executable,'python_version':sys.version.split()[0],'versions':versions}))
"""
    try:
        checked = subprocess.run(
            [binding["python"], "-c", script, encode(list(expected_versions))],
            capture_output=True, text=True, timeout=15, env=env, cwd=ROOT,
        )
        if checked.returncode:
            raise RuntimeError(checked.stderr[-500:] or f"exit {checked.returncode}")
        actual = json.loads(checked.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"冻结运行时无法核验：{exc}") from exc
    if actual.get("python") != binding["python"] or actual.get("python_version") != binding["python_version"]:
        raise RuntimeError("冻结的 Python 解释器或版本已改变，请新建运行")
    if actual.get("versions") != expected_versions:
        raise RuntimeError("冻结的运行时包版本已改变或缺失，请新建运行")


def validate_worker_result(result: dict, spec: dict, binding: dict) -> None:
    checked = WorkerResult.model_validate(result)
    provenance = checked.provenance
    for name in ("benchmark", "task", "backend", "policy"):
        if getattr(provenance, name) != spec[name + "_id"]:
            raise RuntimeError(f"结果来源 {name} 与冻结计划不一致")
    if provenance.seed != spec["seed"]:
        raise RuntimeError("结果随机种子与冻结计划不一致")
    if provenance.executable != binding["python"] or provenance.python != binding["python_version"]:
        raise RuntimeError("结果解释器身份与冻结运行时不一致")
    if binding.get("task_manifest_sha256") and result["provenance"].get("task_manifest_sha256") != binding["task_manifest_sha256"]:
        raise RuntimeError("结果任务清单身份与冻结计划不一致")
    evaluation = spec.get("purpose") == "model_evaluation"
    if result["validation_kind"] != ("model_evaluation" if evaluation else "environment_smoke_test"):
        raise RuntimeError("结果用途与冻结计划不一致")
    if result["provenance"]["is_mock"] is not False or result["provenance"]["eligible_for_comparison"] is not evaluation:
        raise RuntimeError("结果的 Mock 或模型评分标记与用途不一致")
    if evaluation:
        fixed = binding.get("policy", {})
        for key in ("model_id", "model_manifest_sha256", "weights_sha256", "protocol_sha256"):
            if result["provenance"].get(key) != fixed.get(key) or not fixed.get(key):
                raise RuntimeError(f"模型评测结果身份 {key} 与冻结配对不一致")
        if result["provenance"].get("policy_epoch") != spec.get("_policy_epoch"):
            raise RuntimeError("模型评测结果策略 epoch 不一致")
    for package in result_packages(spec):
        if not provenance.versions.get(package) or provenance.versions[package] != binding["versions"].get(package):
            raise RuntimeError(f"结果核心包 {package} 与冻结版本不一致")
    for package, version in provenance.versions.items():
        if version is not None and binding["versions"].get(package) != version:
            raise RuntimeError(f"结果包 {package} 不属于冻结运行时")
    if len(checked.episodes) != spec["episodes"]:
        raise RuntimeError("已完成 episode 数与冻结计划不一致")
    for index, episode in enumerate(checked.episodes):
        if episode.episode != index + 1 or episode.steps > spec["max_steps"]:
            raise RuntimeError("结果 episode 索引或步数与冻结计划不一致")
        if not evaluation and episode.steps < 1:
            raise RuntimeError("环境检查必须执行至少一步")
        if episode.seed is not None and episode.seed != spec["seed"] + index:
            raise RuntimeError("结果 episode 随机种子与冻结计划不一致")
        if not math.isfinite(episode.reward):
            raise RuntimeError("结果包含非有限 reward")
    if evaluation:
        validate_evaluation_score(result, spec, binding)
    encode(result)  # Reject nonfinite values in summary, trajectory and extra details.


def validate_evaluation_score(result: dict, spec: dict, binding: dict) -> None:
    """Accept only a complete, internally consistent fixed-protocol case set."""
    if binding.get("policy", {}).get("integration_plan"):
        from .evaluation_results import validate_integrated_score
        validate_integrated_score(result, spec, binding)
        validate_score_summary(result)
        return
    if spec["benchmark_id"] == "libero":
        from .vla.scoring import validate_cases
        validate_cases(result, spec, binding)
        validate_score_summary(result)
        return
    raise RuntimeError("不支持的旧评测协议；请使用当前三算法的固定评测计划")


def validate_score_summary(result):
    episodes = result["episodes"]
    expected = {"episodes": len(episodes), "completed_episodes": len(episodes),
                "mean_reward": sum(e["reward"] for e in episodes) / len(episodes),
                "mean_steps": sum(e["steps"] for e in episodes) / len(episodes),
                "total_steps": sum(e["steps"] for e in episodes),
                "success_rate": sum(e["success"] for e in episodes) / len(episodes)}
    for key, value in expected.items():
        actual = result["summary"].get(key)
        if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isclose(actual, value, rel_tol=1e-12, abs_tol=1e-12):
            raise RuntimeError(f"评测汇总 {key} 与逐回合重算值不一致")
    duration = result["summary"].get("duration_seconds")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0:
        raise RuntimeError("评测时长无效")


class Store:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(directory / "platform.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL,
                created_at TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS logs (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES runs(id),
                time TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS logs_run ON logs(run_id, cursor);
            CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS idempotency (
                key TEXT PRIMARY KEY, digest TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id)
            );
        """)
        self.db.commit()

    @staticmethod
    def public(run: dict) -> dict:
        return {k: v for k, v in run.items() if not k.startswith("_")}

    def get(self, run_id: str, private=False) -> dict:
        with self.lock:
            row = self.db.execute("SELECT payload FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "运行不存在")
        value = json.loads(row[0])
        return value if private else self.public(value)

    def list(self, limit=200) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT payload FROM runs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [self.public(json.loads(row[0])) for row in rows]

    def page(self, page: int, page_size: int, status: str, query: str) -> dict:
        clauses, values = [], []
        if status != "all":
            clauses.append("status=?")
            values.append(status)
        if query.strip():
            # instr treats %, _ and quotes as ordinary search text, not SQL patterns.
            clauses.append("instr(lower(id || ' ' || json_extract(payload, '$.benchmark_id') || ' ' || json_extract(payload, '$.task_id')), lower(?)) > 0")
            values.append(query.strip())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.lock:
            total = self.db.execute("SELECT COUNT(*) FROM runs" + where, values).fetchone()[0]
            total_pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, total_pages)
            rows = self.db.execute("SELECT payload FROM runs" + where + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                                   [*values, page_size, (page - 1) * page_size]).fetchall()
        return {"items": [self.public(json.loads(row[0])) for row in rows], "total": total,
                "page": page, "page_size": page_size, "total_pages": total_pages}

    def delete(self, run_id: str):
        """Called with the manager's execution barrier held, after workers exit."""
        with self.lock:
            run = self.get(run_id)
            if run["status"] not in TERMINAL:
                raise HTTPException(409, "只能删除已结束的运行，请先停止运行")
            root = self.directory / "runs"
            folder = root / run_id
            if (run_id in {".", ".."} or Path(run_id).name != run_id or root.is_symlink()
                    or folder.is_symlink() or folder.resolve().parent != root.resolve()):
                raise HTTPException(409, "运行数据目录无效，无法删除")
            # Retain each batch's original denominator and idempotency identity.
            # Removed members must never make a partial evaluation look complete.
            batches = []
            for table in ("benchmark_batches", "evaluation_batches"):
                if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    continue
                rows = self.db.execute(f"SELECT id,payload FROM {table} WHERE EXISTS (SELECT 1 FROM json_each({table}.payload, '$.run_ids') WHERE value=?)", (run_id,)).fetchall()
                for row in rows:
                    batch = json.loads(row["payload"])
                    batch["run_ids"].remove(run_id)
                    batch["deleted_tasks"] = batch.get("deleted_tasks", 0) + 1
                    batches.append((table, row["id"], encode(batch)))
            try:
                with self.db:
                    for table, identifier, payload in batches:
                        self.db.execute(f"UPDATE {table} SET payload=? WHERE id=?", (payload, identifier))
                    self.db.execute("DELETE FROM logs WHERE run_id=?", (run_id,))
                    self.db.execute("DELETE FROM idempotency WHERE run_id=?", (run_id,))
                    self.db.execute("DELETE FROM runs WHERE id=?", (run_id,))
                    if folder.exists():
                        shutil.rmtree(folder)
            except OSError as exc:
                # Roll back all database changes so failed cleanup remains visible
                # and can be retried even if some files were already removed.
                raise HTTPException(409, "本地运行数据未能完全删除，运行记录已保留，请检查文件权限后重试") from exc

    def summary(self) -> dict[str, int]:
        with self.lock:
            counts = dict(self.db.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall())
        return {"total_runs": sum(counts.values()), "completed_runs": counts.get("succeeded", 0),
                "active_runs": counts.get("queued", 0) + counts.get("running", 0)}

    def create(self, spec: dict, config: dict, key: str | None, binding: dict | None = None) -> tuple[dict, bool]:
        digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        with self.lock:
            if key:
                row = self.db.execute("SELECT digest,run_id FROM idempotency WHERE key=?", (key,)).fetchone()
                if row:
                    if row["digest"] != digest:
                        raise HTTPException(409, "同一幂等键不能用于不同运行配置")
                    return self.get(row["run_id"]), False
            run = dict(spec, id=uuid.uuid4().hex[:16], status="queued", created_at=now(),
                       started_at=None, finished_at=None, completed_episodes=0,
                       progress=0, error=None, result=None, _runtime_config=config,
                       execution_binding=binding,
                       _command_prefix=[binding["python"], "-u", str(WORKER_SCRIPT)] if binding else None,
                       _expected_versions=dict(binding["versions"]) if binding else None)
            if spec.get("purpose") == "model_evaluation":
                run["_policy_epoch"] = uuid.uuid4().hex
            with self.db:
                self.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], run["status"], run["created_at"], encode(run)))
                if key:
                    self.db.execute("INSERT INTO idempotency VALUES(?,?,?)", (key, digest, run["id"]))
            return self.public(run), True

    def update(self, run_id: str, **changes) -> dict:
        with self.lock:
            run = self.get(run_id, private=True)
            if run["status"] in TERMINAL:
                return self.public(run)
            run.update(changes)
            with self.db:
                self.db.execute("UPDATE runs SET status=?,payload=? WHERE id=?", (run["status"], encode(run), run_id))
            return self.public(run)

    def log(self, run_id: str, message: str, level="info"):
        with self.lock, self.db:
            self.db.execute("INSERT INTO logs(run_id,time,level,message) VALUES(?,?,?,?)", (run_id, now(), level, message[:16000]))

    def logs(self, run_id: str, cursor=0) -> dict:
        self.get(run_id)
        with self.lock:
            rows = self.db.execute("SELECT cursor,time,level,message FROM logs WHERE run_id=? AND cursor>? ORDER BY cursor LIMIT 2000", (run_id, cursor)).fetchall()
        return {"lines": [dict(row) for row in rows], "cursor": rows[-1]["cursor"] if rows else cursor}

    def recover(self):
        with self.lock:
            rows = self.db.execute("SELECT id FROM runs WHERE status NOT IN ('succeeded','failed','cancelled')").fetchall()
        for row in rows:
            self.update(row[0], status="failed", finished_at=now(), error="控制服务已重启，原运行中断。请新建运行；不会自动重复执行。")
            self.log(row[0], "服务重启：未完成运行标记为中断", "warning")


class Manager:
    def __init__(self, directory: Path):
        self.store = Store(directory)
        self.directory = directory
        self.queue: queue.Queue[str | None] = queue.Queue()
        self.stop = threading.Event()
        self.proc_lock = threading.RLock()
        self.processes: dict[str, subprocess.Popen] = {}
        self.policy_processes: dict[str, subprocess.Popen] = {}
        self.executing: set[str] = set()
        self.cache_lock = threading.RLock()
        self.inspection_lock = threading.Lock()
        self.display_lock = threading.Lock()
        self.cached: tuple[float, list, dict] | None = None
        self.cached_config: str | None = None
        self.display_cached: tuple[str, list, dict] | None = None
        self.inspection_checked_at: str | None = None
        self.inspection_error: tuple[str, str] | None = None
        self.inspection_pending: str | None = None
        self.inspection_epoch = 0
        self.thread: threading.Thread | None = None
        self._started = False
        from .execution_capacity import ExecutionCapacity
        self.compute_lock = ExecutionCapacity(directory)
        self.execution_leases = {}
        self._pending_execution_cleanup = {}
        self.models = ModelControl(directory, self.terminate, self.compute_lock)
        self.resource_evaluation = None
        self.model_generation = None
        self.protocol_execution = None
        self.robotwin_execution = None
        self.robocasa_execution = None
        self.robodojo_execution = None
        self.maniskill_execution = None
        self.simpler_execution = None
        self.robotwin_serial_execution = None
        self.robocasa_serial_execution = None
        self.libero_execution = None

    def config(self) -> dict:
        path = self.directory / "settings.json"
        return json.loads(path.read_text()) if path.exists() else {"runtimes": {}}

    def inspect(self, refresh=False) -> tuple[list, dict]:
        # Strict admission keeps its existing 30-second freshness policy. The
        # long-running native probes never hold the presentation snapshot lock.
        with self.inspection_lock:
            config = self.config()
            key = json.dumps(config, sort_keys=True)
            with self.cache_lock:
                if self.config() != config:
                    raise HTTPException(409, "运行时设置已改变，请重新检查")
                if (not refresh and self.cached is not None and self.cached_config == key
                        and time.monotonic() - self.cached[0] <= 30):
                    return self.cached[1], self.cached[2]
                epoch = self.inspection_epoch
                self.inspection_pending = key
            try:
                if refresh:
                    runtimes.invalidate_probe_cache()
                catalog = runtimes.get_catalog(config)
                system = runtimes.probe_system(config)
                with self.cache_lock:
                    if epoch != self.inspection_epoch or self.config() != config:
                        raise HTTPException(409, "运行时设置已改变，请重新检查")
                    self.cached = time.monotonic(), catalog, system
                    self.cached_config = key
                    self.inspection_checked_at = now()
                    self.inspection_error = None
                    return catalog, system
            except Exception as exc:
                with self.cache_lock:
                    if epoch == self.inspection_epoch and self.config() == config:
                        self.inspection_error = key, str(getattr(exc, "detail", exc))[:1000]
                raise
            finally:
                with self.cache_lock:
                    if self.inspection_pending == key:
                        self.inspection_pending = None

    def inspect_display(self, refresh=False) -> tuple[list, dict]:
        """Read-only presentation: no TTL-driven native inspection.

        These copies never authorize execution. Cold/config-changed readers get
        a manifest catalog explicitly marked unchecked; strict callers retain
        inspect(), including its normal expiry and explicit cache invalidation.
        """
        if refresh:
            self.inspect(refresh=True)
        config = self.config()
        key = json.dumps(config, sort_keys=True)
        with self.display_lock:
            with self.cache_lock:
                needs_cold = not (self.cached is not None and self.cached_config == key)
                cold = self.display_cached
            if needs_cold and (cold is None or cold[0] != key):
                # Even package metadata can block on a broken interpreter.
                # Cold display uses only manifests, paths and local OS metadata.
                cold = key, runtimes.display_catalog(config), runtimes.display_system(config)
                with self.cache_lock:
                    if self.config() != config:
                        raise HTTPException(409, "运行时设置已改变，请重新读取")
                    self.display_cached = cold
            with self.cache_lock:
                if self.config() != config:
                    raise HTTPException(409, "运行时设置已改变，请重新读取")
                checked = self.cached is not None and self.cached_config == key
                snapshot = self.cached if checked else cold
                assert snapshot is not None
                catalog, system = deepcopy(snapshot[1:])
                error = self.inspection_error[1] if self.inspection_error and self.inspection_error[0] == key else None
                status = {"state": "error" if error else "checked" if checked else "unchecked",
                          "checked_at": self.inspection_checked_at if checked else None,
                          "stale": bool(checked and time.monotonic() - self.cached[0] > 30),
                          "refreshing": self.inspection_pending == key, "error": error}
                system["runtime_inspection"] = status
                for item in catalog:
                    item["runtime_inspection"] = deepcopy(status)
                return catalog, system

    def start(self):
        # Ownership must precede every restart recovery operation. Constructing
        # the module-level ASGI app alone must not take over a running service.
        if self._started:
            return
        self.compute_lock.start()
        self._started = True
        try:
            self.store.recover()
            if self.protocol_execution is not None:
                from .protocol_execution.task_service import recover_controllers
                recover_controllers(self.protocol_execution)
            self.models.start()
            self.thread = threading.Thread(target=self.dispatch, daemon=True, name="local-scheduler")
            self.thread.start()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def terminate(process: subprocess.Popen):
        # The session leader may already have exited while native helpers remain.
        # We own the process group created by start_new_session, not just its leader.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            process.wait(timeout=5)
            return
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            process.poll()  # Reap our child, allowing its empty process group to vanish.
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=5)

    def close(self, *, release_owner=True):
        if not self._started:
            return
        self.compute_lock.begin_shutdown()
        self.stop.set()
        self.models.close()
        with self.proc_lock:
            active = list(self.processes.items()) + list(self.policy_processes.items())
        for run_id, process in active:
            self.store.update(run_id, status="failed", finished_at=now(), error="服务停止，运行中断")
            self.terminate(process)
        self.queue.put(None)
        if self.thread and self.thread.ident is not None:
            self.thread.join(timeout=10)
        threads = (self.thread, self.models.pretrained.thread)
        if any(thread is not None and thread.is_alive() for thread in threads):
            raise RuntimeError("执行线程仍在收尾，控制面所有权保持占用")
        finish_external_cleanup = getattr(self.models, "finish_external_cleanup", None)
        if finish_external_cleanup:
            finish_external_cleanup()
        for run_id, outcome in list(self._pending_execution_cleanup.items()):
            self._release_native_execution(run_id, outcome)
        if self._pending_execution_cleanup or self.execution_leases:
            raise RuntimeError("执行资源仍在清理，控制面所有权保持占用")
        if release_owner:
            self.compute_lock.close()
            self._started = False

    def execution_fds(self, run_id):
        with self.proc_lock:
            lease = self.execution_leases.get(run_id)
        if lease is None:
            if self.thread is not None and self.thread.is_alive():
                raise RuntimeError("运行缺少有效的执行容量租约")
            return ()  # Standalone diagnostics which never start a scheduler.
        lease.assert_current()
        return lease.pass_fds

    def prepare(self, spec: RunCreate, *, policy_binding=None) -> dict:
        if spec.benchmark_id in RETIRED_BENCHMARKS:
            raise HTTPException(410, "此前期测试任务已移除，请选择 RoboCasa、LIBERO、RoboTwin、ManiSkill 或 SimplerEnv")
        catalog, _ = self.inspect()
        benchmark = next((b for b in catalog if b["id"] == spec.benchmark_id), None)
        if benchmark is None:
            raise HTTPException(422, "未知 benchmark")
        task = next((task for task in benchmark["tasks"] if task["id"] == spec.task_id), None)
        if task is None:
            raise HTTPException(422, "任务不属于所选 benchmark")
        if task.get("available") is False:
            raise HTTPException(409, task.get("reason") or "任务资产或运行配置尚未就绪")
        if spec.benchmark_id == "robotwin":
            state = task.get("task_config_availability", {}).get(spec.robotwin_task_config, {})
            if state.get("available") is False:
                raise HTTPException(409, state.get("reason") or "RoboTwin 所选场景配置的资产尚未就绪")
        if spec.seed + spec.episodes - 1 > 2**31 - 1:
            raise HTTPException(422, "递增的回合种子超出范围")
        robots = task.get("supported_robots", [])
        if spec.robot_id and robots and spec.robot_id not in robots:
            raise HTTPException(422, "此任务不支持所选机器人")
        backend = next((b for b in benchmark["backends"] if b["id"] == spec.backend_id), None)
        if backend is None:
            raise HTTPException(422, "该 benchmark 不支持所选物理后端")
        if not backend["available"]:
            raise HTTPException(409, backend.get("reason") or "该运行时尚未就绪")
        if spec.benchmark_id == "maniskill":
            capabilities = backend.get("capabilities", {})
            if spec.simulation_backend == "physx_cuda" and capabilities.get("gpu_physics_available") is False:
                raise HTTPException(409, "ManiSkill CUDA 物理依赖尚未就绪，请运行 scripts/setup/setup_maniskill.sh --cuda")
            observation = spec.observation_mode or task.get("default_observation_mode")
            modes = task.get("supported_observation_modes", [])
            texture_mode = "any_textures" in modes and observation in {"rgb", "rgbd", "rgb+segmentation"}
            if spec.observation_mode and (observation == "any_textures" or observation not in modes and not texture_mode):
                raise HTTPException(422, "此任务不支持所选观测模式")
            visual = observation not in {None, "state", "state_dict", "none"}
            if visual and capabilities.get("cuda_available") is False:
                raise HTTPException(409, "ManiSkill 视觉观测需要 CUDA PyTorch 与可访问的 GPU")
            needs_renderer = visual or task.get("requires_renderer") or spec.capture_mode != "none" or spec.purpose == "model_evaluation"
            if needs_renderer and capabilities.get("render_device_available") is False:
                raise HTTPException(409, "ManiSkill 当前无法使用 SAPIEN GPU 渲染设备")
        if spec.benchmark_id != "maniskill" and spec.simulation_backend != "physx_cpu":
            raise HTTPException(422, "此 benchmark 的原生物理后端固定，不接受 simulation_backend 覆盖")
        if spec.benchmark_id == "libero" and any((spec.robot_id, spec.control_mode, spec.observation_mode)):
            raise HTTPException(422, "LIBERO 使用原生固定机器人、控制器和观测约定")
        if spec.benchmark_id in {"robocasa", "robotwin"} and spec.observation_mode:
            raise HTTPException(422, "此 benchmark 使用原生观测格式")
        if spec.benchmark_id == "simpler" and spec.observation_mode not in {None, "rgbd"}:
            raise HTTPException(422, "SimplerEnv 使用原生 rgbd 观测")
        if spec.simpler_preset and (spec.benchmark_id != "simpler" or
                spec.simpler_preset not in {preset["id"] for preset in task.get("protocol_presets", [])}):
            raise HTTPException(422, "SimplerEnv 预设不属于所选原生任务")
        evaluation = spec.purpose == "model_evaluation"
        if evaluation:
            if not spec.model_id:
                raise HTTPException(422, "模型评测需要已注册模型")
            policy_binding = policy_binding or self.models.evaluation_binding(spec.model_id, spec.task_id, spec.init_state_index, spec.episodes)
            if policy_binding.get("model_id") != spec.model_id:
                raise HTTPException(422, "评测模型与冻结身份不一致")
            protocol = policy_binding["protocol"]
            expected = {key: protocol[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")}
            if "init_state_index" in protocol:
                expected["init_state_index"] = protocol["init_state_index"]
            if any(getattr(spec, key) != value for key, value in expected.items()) or spec.policy_id != "registered_model" or not spec.model_id:
                raise HTTPException(422, "模型评测必须使用固定案例、种子、时长与注册模型")
        elif spec.model_id is not None:
            raise HTTPException(422, "环境检查不接受模型身份")
        elif spec.policy_id not in {p["id"] for p in benchmark["policies"]}:
            raise HTTPException(422, "所选策略尚未注册")
        binding = freeze_execution_binding(spec.model_dump(), backend)
        if evaluation:
            binding["policy"] = policy_binding
            if policy_binding.get("integration_plan"):
                binding["integration_runner_sha256"] = integration_runner_identity()
                from .benchmark_rpc import freeze_rpc_overlay
                try:
                    overlay = freeze_rpc_overlay(spec.benchmark_id, binding["python_version"])
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                if overlay:
                    binding["rpc_overlay"] = overlay
                    binding["versions"].update(overlay["versions"])
        return binding

    def submit(self, spec: RunCreate, key=None) -> dict:
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        binding = self.prepare(spec)
        run, created = self.store.create(spec.model_dump(), self.config(), key, binding)
        if created:
            self.store.log(run["id"], "运行已入队。单工作进程依次执行，配置及随机种子已冻结。")
            self.queue.put(run["id"])
        return run

    def cancel(self, run_id: str) -> dict:
        with self.proc_lock:
            run = self.store.get(run_id)
            if run.get("protocol_task_controller_id") and run["status"] not in TERMINAL:
                self.cancel(run["protocol_task_controller_id"])
            if run["status"] in TERMINAL:
                return run
            # Establish the cancellation barrier before stopping the process.
            run = self.store.update(run_id, status="cancelled", finished_at=now())
            self.store.log(run_id, "用户请求取消，停止当前进程组并保留已有日志。", "warning")
            process = self.processes.get(run_id)
            policy_process = self.policy_processes.get(run_id)
        if process:
            self.terminate(process)
        if policy_process:
            self.terminate(policy_process)
        if run.get("protocol_task_controller") and self.protocol_execution:
            from .protocol_execution.task_service import finalize_controller_children
            finalize_controller_children(self.protocol_execution, run_id)
        return run

    def delete(self, run_id: str) -> dict:
        with self.proc_lock:
            run = self.store.get(run_id)
            if run.get("source_kind") in {"robodojo_native", "maniskill_native", "simpler_native", "robotwin_serial_native", "robocasa_serial_native", "libero_native"}:
                native = self._native_execution_service(run["source_kind"])
                namespace = run["source_kind"].removesuffix("_native")
                if native is None or not native.get(run[f"{namespace}_execution_id"]).get("deleted"):
                    raise HTTPException(409, "原生评测仍引用这次尝试的结果和录像；请先删除所属评测任务")
            if run.get("protocol_task_controller") or run.get("protocol_task_controller_id"):
                # A stopped controller can still own the prefix and RNG evidence
                # needed by a later attempt, including attempts under a new driver.
                if self.protocol_execution is None:
                    raise HTTPException(409, "无法确认所属评测状态，不能删除任务恢复证据")
                execution = self.protocol_execution.get(run["protocol_execution_id"])
                if not execution.get("deleted") and not execution["results_complete"]:
                    raise HTTPException(409, "所属评测尚未完成，恢复仍需这些运行记录；请先删除评测任务再清理证据")
            if controller := run.get("protocol_task_controller_id"):
                try:
                    parent = self.store.get(controller)
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    parent = {"status": "succeeded"}  # Terminal controller may already be deleted.
                if (parent["status"] not in TERMINAL or controller in self.executing or controller in self.processes
                        or controller in self.policy_processes or controller in self.execution_leases
                        or controller in self._pending_execution_cleanup):
                    raise HTTPException(409, "基准任务会话尚未结束，不能删除其回合证据")
            if (run_id in self.executing or run_id in self.processes or run_id in self.policy_processes
                    or run_id in self.execution_leases or run_id in self._pending_execution_cleanup):
                raise HTTPException(409, "运行进程仍在执行或清理中，请稍后重试")
            if run.get("source_kind") == "model_generation":
                raise HTTPException(409, "模型采集尝试属于持久账本，不能删除诊断或发布来源")
            self.store.delete(run_id)
            if run.get("source_kind") == "qualified_composed_instances" and self.resource_evaluation:
                self.resource_evaluation.release_run(run_id)
        return {"id": run_id, "deleted": True}

    def dispatch(self):
        while not self.stop.is_set():
            run_id = self.queue.get()
            if run_id is None:
                break
            with self.proc_lock:
                try:
                    run = self.store.get(run_id)
                except HTTPException as exc:
                    if exc.status_code == 404:
                        continue  # A cancelled queued run may have been deleted.
                    raise
                if run["status"] in TERMINAL:
                    continue
                self.executing.add(run_id)
            try:
                self.execute(run_id)
            except Exception as exc:
                self.store.log(run_id, str(exc), "error")
                self.store.update(run_id, status="failed", finished_at=now(), error=str(exc))
            finally:
                with self.proc_lock:
                    self.executing.discard(run_id)

    @contextmanager
    def policy_session(self, run_id):
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued" or run.get("purpose") != "model_evaluation":
            yield None
            return
        output = self.directory / "runs" / run_id
        output.mkdir(parents=True, exist_ok=True)
        config = self.models.policy_config(run)
        if config.get("external_service"):
            from .external_policy.protocol import write_private
            cancelled = lambda: self.stop.is_set() or self.store.get(run_id)["status"] not in {"queued", "running"}
            with self.models.sessions.session(config, cancel=cancelled) as client_config:
                path = output / "policy-client-private.json"
                write_private(path, client_config)
                yield path
            return
        atomic_json(output / "policy-private.json", config)
        ready = output / "policy-ready-private.json"
        with (output / "policy.log").open("w") as log:
            with self.proc_lock:
                if self.store.get(run_id)["status"] != "queued" or self.stop.is_set():
                    yield None
                    return
                process = subprocess.Popen([run["execution_binding"]["policy"]["runtime"]["python"], "-u", "-m",
                    "local_platform.policy_runtime", "--config", str(output / "policy-private.json"), "--ready-file", str(ready)],
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    pass_fds=self.execution_fds(run_id))
                self.policy_processes[run_id] = process
            try:
                self.store.log(run_id, "加载已冻结的真实检查点，等待独立策略进程就绪。")
                deadline = time.monotonic() + (1800 if "vla_key" in config else 30)
                while not ready.exists():
                    if process.poll() is not None:
                        raise RuntimeError("策略进程启动失败：" + (output / "policy.log").read_text()[-2000:])
                    if self.store.get(run_id)["status"] != "queued" or self.stop.is_set():
                        raise RuntimeError("等待策略就绪期间运行已停止")
                    if time.monotonic() > deadline:
                        raise RuntimeError("独立策略进程启动超时")
                    time.sleep(.05)
                identity = bounded_json(ready)
                if identity["manifest_sha256"] != run["execution_binding"]["policy"]["model_manifest_sha256"]:
                    raise RuntimeError("就绪策略进程的模型身份不一致")
                integration = config.get("integration_plan")
                if integration and (identity.get("protocol_version") != "2.0.0"
                                    or identity.get("integration_plan_sha256") != integration["sha256"]
                                    or identity.get("input_profile_id") != integration["input_profile"]
                                    or identity.get("output_profile_id") != integration["output_profile"]):
                    raise RuntimeError("就绪策略进程的适配协议或冻结计划不一致")
                from .vla.benchmark_policy import configuration as benchmark_policy_configuration
                benchmark_policy = benchmark_policy_configuration(config)
                if benchmark_policy is not None and identity.get("validation", {}).get("benchmark_policy") != benchmark_policy:
                    raise RuntimeError("策略进程未证明基准要求的任务级随机流与回合上下文生命周期")
                if benchmark_policy is not None:
                    from .protocol_execution.rng_evidence import ready_evidence
                    expected_rng = ready_evidence({"model_identity": run["execution_binding"]["policy"],
                        "integration_plan": integration}, config["benchmark_rng_directory"], config.get("benchmark_rng_restore"))
                    if identity.get("validation", {}).get("benchmark_rng_checkpoint") != expected_rng:
                        raise RuntimeError("策略进程未证明任务随机状态保存与恢复身份")
                client_config = {key: config[key] for key in ("scope", "binding", "token")}
                if benchmark_policy is not None:
                    client_config["benchmark_policy"] = benchmark_policy
                    client_config["benchmark_rng_directory"] = config["benchmark_rng_directory"]
                    client_config["benchmark_rng_checkpoint"] = expected_rng
                    if config.get("benchmark_rng_restore") is not None:
                        client_config["benchmark_rng_restore"] = config["benchmark_rng_restore"]
                client_config.update(endpoint=identity["endpoint"], model_identity=run["execution_binding"]["policy"])
                if integration:
                    client_config["integration_plan"] = integration
                client_config["validation"] = identity.get("validation")
                path = output / "policy-client-private.json"
                atomic_json(path, client_config)
                yield path
            finally:
                self.terminate(process)
                with self.proc_lock:
                    self.policy_processes.pop(run_id, None)

    def _native_execution_service(self, source):
        return {"robotwin_native": self.robotwin_execution,
                "robocasa_native_stream": self.robocasa_execution,
                "robodojo_native": self.robodojo_execution,
                "maniskill_native": self.maniskill_execution,
                "simpler_native": self.simpler_execution,
                "robotwin_serial_native": self.robotwin_serial_execution,
                "robocasa_serial_native": self.robocasa_serial_execution,
                "libero_native": self.libero_execution}.get(source)

    def _release_native_execution(self, run_id, outcome):
        # Failed cleanup retains the lease and the owner FD until an explicit
        # shutdown retry proves that every worker/model process has exited.
        self._pending_execution_cleanup[run_id] = outcome
        service = self._native_execution_service(self.store.get(run_id).get("source_kind"))
        if service is None:
            raise RuntimeError("独立原生执行服务缺失，无法确认进程已退出")
        service.assert_stopped(run_id)
        with self.proc_lock:
            lease = self.execution_leases[run_id]
        from .execution_capacity import InheritedLeaseBusy
        waiting = False
        while True:
            try:
                lease.release(outcome=outcome)
                break
            except InheritedLeaseBusy:
                if not waiting:
                    self.store.log(run_id, "原生进程组已退出，等待继承容量锁的辅助进程结束。", "warning")
                    waiting = True
                # Preserve the lock and keep stop/control requests responsive.
                # Identity, permission and other cleanup errors still propagate.
                if self.stop.wait(.2):
                    raise
        with self.proc_lock:
            self.execution_leases.pop(run_id)
            self._pending_execution_cleanup.pop(run_id)

    def execute(self, run_id: str):
        lease = self.compute_lock.claim("run", run_id, mode="exclusive",
            cancel=lambda: self.stop.is_set() or self.store.get(run_id)["status"] != "queued")
        if lease is None:
            return
        with self.proc_lock:
            self.execution_leases[run_id] = lease
        outcome, external_cleanup_pending = "failed", False
        source = self.store.get(run_id).get("source_kind")
        try:
            lease.assert_current()
            if self.stop.is_set() or self.store.get(run_id)["status"] != "queued":
                return
            resource = self.resource_evaluation if source == "qualified_composed_instances" else None
            if source == "model_generation":
                resource = self.model_generation
                if resource is None:
                    raise RuntimeError("模型采集执行服务未装配")
            if source == "protocol_cases":
                resource = self.protocol_execution
                if resource is None:
                    raise RuntimeError("协议案例执行服务未装配")
            if source in {"robotwin_native", "robocasa_native_stream"}:
                raise RuntimeError("旧 RoboTwin/RoboCasa v2 执行已退役，请使用对应原生 v3 新任务")
            if source in {"robotwin_native", "robocasa_native_stream", "robodojo_native", "maniskill_native", "simpler_native", "robotwin_serial_native", "robocasa_serial_native", "libero_native"}:
                native_service = self._native_execution_service(source)
                if native_service is None:
                    raise RuntimeError("独立原生执行服务未装配")
                native_service.prepare_run(run_id)
                native_service.execute_environment(run_id)
            else:
                if resource:
                    resource.prepare_run(run_id)
                with self.policy_session(run_id) as policy_config:
                    if resource:
                        resource.execute_environment(run_id, policy_config)
                    else:
                        self.execute_environment(run_id, policy_config)
            lease.assert_current()
            status = self.store.get(run_id)["status"]
            outcome = {"succeeded": "completed", "cancelled": "cancelled", "interrupted": "interrupted"}.get(status, "failed")
        except Exception as exc:
            if source == "protocol_cases" and self.protocol_execution:
                from .protocol_execution.task_service import record_controller_failure
                record_controller_failure(self.protocol_execution, run_id, exc)
            from .external_policy import ExternalCleanupPending
            if isinstance(exc, ExternalCleanupPending):
                self.models.cleanup.hold(lease, exc.session_ids)
                external_cleanup_pending = True
            raise
        finally:
            if source == "protocol_cases" and self.protocol_execution:
                from .protocol_execution.task_service import finalize_controller_children
                finalize_controller_children(self.protocol_execution, run_id)
            if source in {"robotwin_native", "robocasa_native_stream", "robodojo_native", "maniskill_native", "simpler_native", "robotwin_serial_native", "robocasa_serial_native", "libero_native"}:
                self._release_native_execution(run_id, outcome)
            else:
                if not external_cleanup_pending:
                    try:
                        lease.release(outcome=outcome)
                    except Exception as exc:
                        if source == "protocol_cases" and self.protocol_execution:
                            from .protocol_execution.task_service import record_controller_failure
                            record_controller_failure(self.protocol_execution, run_id, exc)
                        raise
                with self.proc_lock:
                    self.execution_leases.pop(run_id, None)
                if source == "protocol_cases" and self.protocol_execution and outcome == "completed" and not external_cleanup_pending:
                    from .protocol_execution.task_service import record_controller_success
                    record_controller_success(self.protocol_execution, run_id)

    def execute_environment(self, run_id: str, policy_config=None):
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued":
            return
        output = self.directory / "runs" / run_id
        output.mkdir(parents=True, exist_ok=True)
        spec = RunCreate.model_validate({name: run[name] for name in RunCreate.model_fields if name in run}).model_dump()
        binding = run.get("execution_binding")
        if binding and binding.get("task_manifest_sha256"):
            if manifest_digest(spec["benchmark_id"]) != binding["task_manifest_sha256"]:
                raise RuntimeError("任务清单在排队期间已改变，请重新提交")
            spec["task_manifest_sha256"] = binding["task_manifest_sha256"]
        if binding and binding.get("source_path"):
            spec["source_path"] = binding["source_path"]
        (output / "spec.json").write_text(encode(spec), encoding="utf-8")
        if not binding or not run.get("_command_prefix") or not run.get("_expected_versions"):
            raise RuntimeError("历史运行缺少冻结执行身份，请新建运行")
        argv = run["_command_prefix"] + ["--spec", str(output / "spec.json"), "--output-dir", str(output)]
        if policy_config:
            argv += ["--policy-config", str(policy_config)]
        env = os.environ.copy()
        env.update(PYTHONUNBUFFERED="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4")
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        if binding.get("rpc_overlay"):
            from .benchmark_rpc import configure_rpc_overlay
            configure_rpc_overlay(binding["rpc_overlay"], env)
        if spec["capture_mode"] == "video":
            import imageio_ffmpeg
            env["SIM_PLATFORM_FFMPEG"] = imageio_ffmpeg.get_ffmpeg_exe()
        verify_execution_binding(binding, run["_expected_versions"], env)
        self.store.log(run_id, "启动冻结的独立本地执行器：" + " ".join(argv))
        with self.proc_lock:
            if self.store.get(run_id)["status"] != "queued" or self.stop.is_set():
                return
            self.store.update(run_id, status="running", started_at=now())
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace",
                                       start_new_session=True, bufsize=1, pass_fds=self.execution_fds(run_id))
            self.processes[run_id] = process
        lines: queue.Queue[str | None] = queue.Queue()

        def read_output():
            assert process.stdout is not None
            with process.stdout:
                for line in process.stdout:
                    lines.put(line.rstrip())
            lines.put(None)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        deadline = time.monotonic() + spec["max_wall_seconds"]
        completed = 0
        recent: list[str] = []
        try:
            with (output / "worker.log").open("w", encoding="utf-8") as logfile:
                while True:
                    if time.monotonic() > deadline:
                        self.terminate(process)
                        raise RuntimeError(f"运行超过 {spec['max_wall_seconds']} 秒预算，已终止执行器")
                    try:
                        line = lines.get(timeout=0.25)
                    except queue.Empty:
                        if self.stop.is_set() or process.poll() is not None:
                            self.terminate(process)
                        continue
                    if line is None:
                        break
                    logfile.write(line + "\n")
                    logfile.flush()
                    if not line:
                        continue
                    recent = (recent + [line])[-8:]
                    try:
                        event = json.loads(line)
                    except (ValueError, TypeError):
                        event = {"type": "log", "message": line}
                    if not isinstance(event, dict):
                        event = {"type": "log", "message": line}
                    kind = event.get("type")
                    if kind == "episode":
                        completed = min(completed + 1, spec["episodes"])
                        self.store.update(run_id, completed_episodes=completed, progress=completed / spec["episodes"])
                        self.store.log(run_id, f"Episode {completed}/{spec['episodes']} · reward={event.get('reward', '—')} · steps={event.get('steps', '—')}")
                    elif kind == "progress":
                        count = min(int(event.get("completed_episodes", completed)), spec["episodes"])
                        self.store.update(run_id, completed_episodes=count, progress=count / spec["episodes"])
                    elif kind != "result":
                        self.store.log(run_id, str(event.get("message", line)), event.get("level", "info"))
            code = process.wait(timeout=10)
            if self.store.get(run_id)["status"] in TERMINAL:
                return
            if code:
                raise RuntimeError(f"本地执行器退出码 {code}：" + "\n".join(recent)[-1500:])
            result_path = output / "result.json"
            if not result_path.is_file() or result_path.stat().st_size > 32 * 1024 * 1024:
                raise RuntimeError("执行器未生成有效结果文件")
            result = json.loads(result_path.read_text())
            validate_worker_result(result, {**spec, "_policy_epoch": run.get("_policy_epoch")}, binding)
            if binding.get("policy", {}).get("integration_plan"):
                from .evaluation_results import verify_integrated_trace
                verify_integrated_trace(output / "policy-actions.jsonl", result)
            if spec["capture_mode"] != "none":
                read_manifest(output, {**spec, "status": "running"}, require_complete=True)
            self.execution_fds(run_id)  # Fence result publication under the owning lease.
            self.store.update(run_id, status="succeeded", finished_at=now(), progress=1,
                              completed_episodes=spec["episodes"], result=result)
            self.store.log(run_id, "真实环境验证完成，结果及来源信息已写入本地存储。")
        finally:
            self.terminate(process)
            reader.join(timeout=1)
            with self.proc_lock:
                self.processes.pop(run_id, None)


def create_app(data_dir: Path | None = None) -> FastAPI:
    manager = Manager(data_dir or Path(os.environ.get("SIM_PLATFORM_DATA", str(ROOT / ".local-data"))))

    from .model_registry import Registry, mount_model_registry_api
    from .external_policy import ExternalSessions
    from .model_entry.control import VersionedModels, consumer_identity
    from .model_entry.validation import ExternalValidations
    from .model_entry.cleanup import ExternalCleanup
    from .model_entry.api import mount_external_models_api
    model_registry = Registry(manager.directory)
    external_sessions = ExternalSessions(manager.directory)
    external_cleanup = ExternalCleanup(external_sessions, manager.compute_lock)
    external_validations = ExternalValidations(manager.directory, model_registry, external_sessions, manager.compute_lock, external_cleanup)
    manager.models = VersionedModels(manager.models, model_registry, external_sessions, external_validations, external_cleanup)

    from .protocol_plans import ProtocolPlanService, mount_protocol_plans_api
    from .resources.api import mount_resource_api
    from .resources.service import ResourceService
    from .resource_files.service import ResourceFileService
    from .resource_files.api import mount_resource_files_api
    from .resource_files.packages import ResourcePackageService
    from .resource_files.package_api import mount_resource_packages_api
    from .resource_files.gc_api import mount_resource_gc_api
    from .asset_inspection.service import AssetInspectionService
    from .asset_inspection.api import mount_asset_inspection_api
    from .asset_capabilities.service import AssetCapabilityService
    from .asset_capabilities.api import mount_asset_capabilities_api
    from .scene_composition.service import SceneCompositionService
    from .scene_composition.api import mount_scene_composition_api
    from .composed_tasks.service import ComposedTaskService
    from .composed_tasks.api import mount_composed_tasks_api
    from .resource_execution.service import ResourceExecutionService
    from .resource_execution.api import mount_resource_execution_api
    from .data_assets.api import mount_data_assets_api
    from .data_assets.service import DataAssetService
    from .dataset_assets import PublishedDatasetAssets
    from .data_assets.composition import DatasetCompositionService
    from .data_assets.acquisition import OfficialAcquisitionService
    from .resource_generation.bindings import ResourceGenerationBindings
    from .resource_generation.api import mount_resource_generation_api
    from .resource_evaluation.service import ResourceEvaluationService
    from .resource_evaluation.api import mount_resource_evaluation_api
    from .model_generation.api import mount_model_generation_api
    from .protocol_execution.service import ProtocolExecutionService
    from .protocol_execution.api import mount_protocol_execution_api
    from .robotwin_execution.model_registry import RoboTwinModelRegistry
    from .robotwin_execution.service import RoboTwinExecutionService
    from .robotwin_execution.api import mount_robotwin_execution_api
    from .robocasa_execution.model_registry import RoboCasaModelRegistry
    from .robocasa_execution.service import RoboCasaExecutionService
    from .robocasa_execution.api import mount_robocasa_execution_api
    from .generation.api import mount_generation_api
    from .generation_workbench import GenerationWorkbench, mount_generation_workbench_api
    from .generation.catalog import get_catalog as generation_catalog
    from .generation.catalog import resolve_recipe as resolve_generation_recipe
    from .generation.preview import mount_preview_api
    from .generation_batches.controls import BatchMutationGate, ControlledGenerationService, ControlledModelGenerationService
    from .generation_batches.service import BatchService
    from .generation_batches.api import mount_generation_batches_api
    from .generation.capture import mount_capture_api
    from .generation.capture_admission import AdmissionCaptureService, get_catalog as capture_admission_catalog
    batch_gate = BatchMutationGate()
    generation = ControlledGenerationService(manager, lambda: generation_catalog(manager.config()),
        recipe_resolver=lambda recipe_id: resolve_generation_recipe(manager.config(), recipe_id),
        display_loader=generation_catalog, batch_gate=batch_gate)
    capture = AdmissionCaptureService(manager, generation, catalog=lambda: capture_admission_catalog(generation.catalog()))
    resources = ResourceService(manager.directory)
    resource_execution = ResourceExecutionService(resources, manager.directory)
    resource_files = ResourceFileService(resources, manager.directory, blob_root=os.environ.get("SIM_PLATFORM_RESOURCE_BLOBS"))
    resource_packages = ResourcePackageService(resource_files)
    asset_inspection = AssetInspectionService(resource_files, manager.directory)
    asset_capabilities = AssetCapabilityService(resource_files, asset_inspection)
    scene_composition = SceneCompositionService(resource_files, manager.directory)
    composed_tasks = ComposedTaskService(resource_files, manager.directory)
    data_assets = DataAssetService(manager.directory)
    official_acquisitions = OfficialAcquisitionService(data_assets, manager.directory)
    resource_generation = ResourceGenerationBindings(composed_tasks, manager.directory)
    resource_evaluation = ResourceEvaluationService(manager, composed_tasks)
    manager.resource_evaluation = resource_evaluation
    generation.resource_bindings = resource_generation
    dataset_assets = PublishedDatasetAssets(data_assets, generation, resources)
    model_generation = ControlledModelGenerationService(manager, resource_evaluation, data_assets, dataset_assets, batch_gate=batch_gate)
    manager.model_generation = model_generation
    generation_workbench = GenerationWorkbench(generation, resources.repository, manager.models, data_assets.registry)
    generation_batches = BatchService(manager, generation, model_generation, data_assets, dataset_assets, resources.repository, batch_gate)
    batch_gate.attach(generation_batches)
    protocol_plans = ProtocolPlanService(manager.directory)
    dataset_compositions = DatasetCompositionService(data_assets, dataset_assets)
    protocol_execution = ProtocolExecutionService(manager, protocol_plans)
    manager.protocol_execution = protocol_execution
    robotwin_models = RoboTwinModelRegistry(manager)
    manager.models.legacy.robotwin_registry = robotwin_models
    robotwin_execution = RoboTwinExecutionService(manager, protocol_plans, robotwin_models)
    manager.robotwin_execution = robotwin_execution
    robocasa_models = RoboCasaModelRegistry(manager)
    manager.models.legacy.robocasa_registry = robocasa_models
    robocasa_execution = RoboCasaExecutionService(manager, protocol_plans, robocasa_models)
    manager.robocasa_execution = robocasa_execution
    from .robodojo.service import RoboDojoExecutionService
    from .robodojo.api import mount_robodojo_execution_api
    robodojo_execution = RoboDojoExecutionService(manager, protocol_plans)
    from .maniskill_execution.service import ManiSkillExecutionService
    from .maniskill_execution.api import mount_maniskill_execution_api
    maniskill_execution = ManiSkillExecutionService(manager, protocol_plans)
    from .simpler_execution.service import SimplerExecutionService
    from .simpler_execution.api import mount_simpler_execution_api
    simpler_execution = SimplerExecutionService(manager, protocol_plans)
    from .robotwin_serial.service import RoboTwinSerialService
    from .robotwin_serial.api import mount_robotwin_serial_api
    robotwin_serial_execution = RoboTwinSerialService(manager, protocol_plans, robotwin_models)
    from .robocasa_serial.service import RoboCasaSerialService
    from .robocasa_serial.api import mount_robocasa_serial_api
    robocasa_serial_execution = RoboCasaSerialService(manager, protocol_plans, robocasa_models)
    from .libero_execution.service import LiberoExecutionService
    from .libero_execution.api import mount_libero_execution_api
    libero_execution = LiberoExecutionService(manager, protocol_plans)
    from .evaluation_lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
    lifecycle, protocol_plans, protocol_execution, robotwin_execution, robocasa_execution, robodojo_execution, maniskill_execution, simpler_execution, robotwin_serial_execution, robocasa_serial_execution, libero_execution = bind_evaluation_lifecycle(
        manager, protocol_plans, protocol_execution, robotwin_execution, robocasa_execution, robodojo_execution, maniskill_execution, simpler_execution, robotwin_serial_execution, robocasa_serial_execution, libero_execution)
    manager.protocol_execution = protocol_execution
    manager.robotwin_execution = robotwin_execution
    manager.robocasa_execution = robocasa_execution
    manager.robodojo_execution = robodojo_execution
    manager.maniskill_execution = maniskill_execution
    manager.simpler_execution = simpler_execution
    manager.robotwin_serial_execution = robotwin_serial_execution
    manager.robocasa_serial_execution = robocasa_serial_execution
    manager.libero_execution = libero_execution
    from .composed_evaluations.service import ComposedEvaluationService
    from .composed_evaluations.api import mount_composed_evaluations_api
    composed_evaluations = ComposedEvaluationService(manager, protocol_plans, protocol_execution, robotwin_execution, robocasa_execution)
    composed_evaluations = lifecycle.bind_composed(composed_evaluations)
    from .evaluation_comparison import EvaluationComparisonService
    from .evaluation_comparison_reports import ComparisonReportStore
    from .evaluation_comparison_api import mount_evaluation_comparison_api
    evaluation_comparison = ComparisonReportStore(EvaluationComparisonService(manager.store),
                                                 manager.directory / "comparison-reports")

    @asynccontextmanager
    async def lifespan(app):
        started = []
        try:
            manager.start()
            resource_evaluation.start()
            dataset_assets.start()
            for service in (robotwin_models, robocasa_models, model_generation, generation, dataset_compositions, official_acquisitions, capture, generation_batches):
                started.append(service)
                service.start()
            yield
        finally:
            errors = []
            if manager._started:
                manager.compute_lock.begin_shutdown()
            for service in reversed(started):
                try:
                    service.close()
                except BaseException as exc:
                    errors.append(exc)
            try:
                manager.close(release_owner=not errors)
            except BaseException as exc:
                errors.append(exc)
            if errors:
                # A live publication thread may have no child process left to
                # inherit the owner FD. Keep our FD and databases until that
                # thread can be reaped; never permit a concurrent recovery.
                raise RuntimeError("服务收尾未完成，已停止接单并保留控制面与数据所有权") from errors[0]
            try:
                resources.close()
            finally:
                data_assets.close()

    app = FastAPI(title="Sim Platform · 本地仿真工作台", version="0.11.0-dev", lifespan=lifespan)
    app.state.manager = manager
    app.state.model_registry = model_registry
    app.state.external_validations = external_validations
    mount_model_registry_api(app, model_registry, validate=external_validations.submit, current_identity=consumer_identity)
    mount_external_models_api(app, external_validations)
    from .execution_capacity.api import mount_execution_capacity_api
    mount_execution_capacity_api(app, manager.compute_lock)
    app.state.generation = generation
    app.state.capture = capture
    app.state.resources = resources
    app.state.resource_execution = resource_execution
    app.state.resource_files = resource_files
    app.state.resource_packages = resource_packages
    app.state.asset_inspection = asset_inspection
    app.state.asset_capabilities = asset_capabilities
    app.state.scene_composition = scene_composition
    app.state.composed_tasks = composed_tasks
    app.state.data_assets = data_assets
    app.state.official_acquisitions = official_acquisitions
    app.state.resource_generation = resource_generation
    app.state.resource_evaluation = resource_evaluation
    app.state.model_generation = model_generation
    app.state.generation_batches = generation_batches
    app.state.dataset_assets = dataset_assets
    app.state.protocol_plans = protocol_plans
    app.state.evaluation_lifecycle = lifecycle
    app.state.protocol_execution = protocol_execution
    app.state.robotwin_execution = robotwin_execution
    app.state.robotwin_models = robotwin_models
    app.state.robocasa_execution = robocasa_execution
    app.state.robodojo_execution = robodojo_execution
    app.state.maniskill_execution = maniskill_execution
    app.state.simpler_execution = simpler_execution
    app.state.robotwin_serial_execution = robotwin_serial_execution
    app.state.robocasa_serial_execution = robocasa_serial_execution
    app.state.libero_execution = libero_execution
    app.state.robocasa_models = robocasa_models
    app.state.composed_evaluations = composed_evaluations
    app.state.evaluation_comparison = evaluation_comparison
    mount_evaluation_comparison_api(app, evaluation_comparison)
    mount_protocol_plans_api(app, protocol_plans)
    mount_evaluation_lifecycle_api(app, lifecycle)
    app.state.dataset_compositions = dataset_compositions
    mount_protocol_execution_api(app, protocol_execution)
    mount_robotwin_execution_api(app, robotwin_execution)
    mount_robocasa_execution_api(app, robocasa_execution)
    mount_robodojo_execution_api(app, robodojo_execution)
    mount_maniskill_execution_api(app, maniskill_execution)
    mount_simpler_execution_api(app, simpler_execution)
    mount_robotwin_serial_api(app, robotwin_serial_execution)
    mount_robocasa_serial_api(app, robocasa_serial_execution)
    mount_libero_execution_api(app, libero_execution)
    from .evaluation_media import mount_evaluation_media_api
    app.state.evaluation_media = mount_evaluation_media_api(app, manager)
    mount_composed_evaluations_api(app, composed_evaluations)
    mount_resource_api(app, resources)
    mount_resource_execution_api(app, resource_execution)
    mount_resource_files_api(app, resource_files)
    mount_resource_packages_api(app, resource_packages)
    mount_resource_gc_api(app, resource_files.gc)
    mount_asset_inspection_api(app, asset_inspection)
    mount_asset_capabilities_api(app, asset_capabilities)
    mount_scene_composition_api(app, scene_composition)
    mount_composed_tasks_api(app, composed_tasks)
    mount_data_assets_api(app, data_assets)
    mount_generation_api(app, generation)
    app.state.generation_workbench = generation_workbench
    mount_generation_workbench_api(app, generation_workbench)
    mount_resource_generation_api(app, generation, resource_generation)
    mount_resource_evaluation_api(app, resource_evaluation)
    mount_model_generation_api(app, model_generation)
    mount_generation_batches_api(app, generation_batches)
    mount_preview_api(app, generation)
    mount_capture_api(app, capture)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "PUT", "DELETE", "PATCH"} and origin:
            from urllib.parse import urlsplit
            parsed = urlsplit(origin)
            if parsed.netloc != request.headers.get("host") or parsed.scheme not in {"http", "https"}:
                return JSONResponse({"detail": "仅允许同源本地工作台请求"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": "0.11.0-dev", "mode": "local", "data_dir": str(manager.directory)}

    @app.get("/api/overview")
    def overview():
        catalog, system = manager.inspect_display()
        runs = manager.store.list(limit=5)
        return {"system": system, "benchmarks": catalog, "runs": runs,
                "summary": {**manager.store.summary(),
                            "available_benchmarks": sum(any(b["available"] for b in x["backends"]) for x in catalog)}}

    @app.get("/api/benchmarks")
    def benchmarks(refresh: bool = False):
        return {"items": manager.inspect_display(refresh)[0]}

    @app.get("/api/system")
    def system(refresh: bool = False):
        return manager.inspect_display(refresh)[1]

    @app.get("/api/runs")
    def runs(page: int = Query(default=1, ge=1), page_size: int = Query(default=200, ge=1, le=200),
             status: Literal["all", "queued", "running", "succeeded", "failed", "cancelled"] = "all",
             query: str = Query(default="", max_length=300)):
        return manager.store.page(page, page_size, status, query)

    @app.get("/api/models")
    def models():
        from .vla.catalog import MODELS
        return {"items": [model for model in manager.models.list()
                          if model.get("model_kind") in {"vision_language_action", "external_policy_v2"}
                          and model.get("algorithm") in MODELS], "protocols": []}

    @app.post("/api/models", status_code=201, deprecated=True)
    def register_model():
        raise HTTPException(410, "倒立摆测试模型导入已移除；请使用已支持的机器人模型适配器")

    @app.get("/api/models/pretrained")
    def pretrained_models():
        from .vla.installation_catalog import catalog
        return {"items": catalog(manager.models.pretrained)}

    @app.post("/api/models/pretrained/{key}/validate", status_code=202)
    def validate_pretrained_model(key: str):
        return manager.models.pretrained.submit(key)

    @app.post("/api/models/{model_id}/cancel-validation")
    def cancel_model_validation(model_id: str):
        if robotwin_models.owns(manager.models.model(model_id)):
            return robotwin_models.cancel(model_id)
        if robocasa_models.owns(manager.models.model(model_id)):
            return robocasa_models.cancel(model_id)
        return manager.models.pretrained.cancel(model_id)

    @app.get("/api/models/{model_id}")
    def model(model_id: str):
        return manager.models.model(model_id)

    @app.get("/api/models/{model_id}/artifacts/{name}")
    def model_artifact(model_id: str, name: str):
        registered = manager.models.model(model_id)
        if registered["status"] != "READY" or name not in {"manifest.json", "validation.json"}:
            raise HTTPException(404, "已验证模型产物不存在")
        if registered.get("model_kind") == "external_policy_v2":
            payload = registered["descriptor"] if name == "manifest.json" else registered.get("validation")
            if name == "validation.json" and (not isinstance(payload, dict)
                    or payload.get("report_kind") != "protocol_io" or payload.get("passed") is not True):
                raise HTTPException(409, "当前外部模型缺少有效的协议 I/O 验证报告")
            return JSONResponse(payload, headers={"Content-Disposition": f'attachment; filename="{registered["id"]}-{name}"'})
        folder = manager.directory / "models" / model_id
        try:
            if folder.is_symlink() or folder.resolve().parent != (manager.directory / "models").resolve():
                raise ValueError("模型目录无效")
            path = artifact_path(folder, name)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise HTTPException(409, "模型产物缺失或超出大小限制")
        if name == "manifest.json" and digest(bounded_json(path)) != registered["manifest_sha256"]:
            raise HTTPException(409, "模型清单与注册摘要不一致")
        return FileResponse(path, media_type="application/json",
                            filename=f"{model_id}-{name}")

    @app.get("/api/training/jobs")
    def training_jobs():
        raise HTTPException(410, "旧训练入口已移除；训练接入属于下一阶段")

    @app.post("/api/training/jobs", status_code=202, deprecated=True)
    def train():
        raise HTTPException(410, "前期倒立摆 CEM 训练入口已移除")

    @app.get("/api/training/jobs/{job_id}")
    def training_job(job_id: str):
        raise HTTPException(410, "旧训练入口已移除；训练接入属于下一阶段")

    @app.post("/api/training/jobs/{job_id}/cancel")
    def cancel_training(job_id: str):
        raise HTTPException(410, "旧训练入口已移除；训练接入属于下一阶段")

    @app.post("/api/runs", status_code=202)
    def submit(spec: RunCreate, idempotency_key: str | None = Header(default=None)):
        if spec.model_id is not None or spec.purpose == "model_evaluation" or spec.policy_id == "registered_model":
            raise HTTPException(422, "模型评测请通过固定方案冻结执行；运行接口仅用于环境检查")
        return manager.submit(spec, idempotency_key)

    @app.get("/api/runs/{run_id}")
    def run(run_id: str):
        from .run_presentation import present_run
        return present_run(manager.store.get(run_id), manager.directory / "runs")

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: str):
        return manager.delete(run_id)

    @app.get("/api/runs/{run_id}/logs")
    def logs(run_id: str, cursor: int = 0):
        return manager.store.logs(run_id, cursor)

    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str):
        return manager.cancel(run_id)

    @app.get("/api/runs/{run_id}/media")
    def media(run_id: str):
        run = manager.store.get(run_id)
        try:
            data = read_manifest(manager.directory / "runs" / run_id, run)
        except (ValueError, OSError) as exc:
            data = {"mode": run.get("capture_mode", "none"), "status": "error",
                    "frame_count": 0, "clips": [], "error": f"媒体记录不可用：{exc}"}
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/runs/{run_id}/artifacts/{name}")
    def artifact(run_id: str, name: str):
        run = manager.store.get(run_id)
        directory = manager.directory / "runs" / run_id
        if name == "policy-actions.jsonl":
            from .evaluation_limits import MAX_ACTION_TRACE_BYTES
            trace = ((run.get("result") or {}).get("provenance") or {}).get("action_trace")
            if (run["status"] != "succeeded" or not isinstance(trace, dict)
                    or trace.get("file") != name or trace.get("schema") not in {
                        "libero-executed-actions.v1", "model-executed-actions.v2", "model-executed-actions.v3"}):
                raise HTTPException(404, "完整动作记录尚未生成")
            try:
                path = artifact_path(directory, name)
                with path.open("rb") as stream:
                    content = stream.read(MAX_ACTION_TRACE_BYTES + 1)
                if (len(content) > MAX_ACTION_TRACE_BYTES or len(content) != trace.get("size_bytes")
                        or hashlib.sha256(content).hexdigest() != trace.get("sha256")):
                    raise ValueError("动作记录与完成报告不一致")
                return Response(content, media_type="application/x-ndjson", headers={
                    "Content-Disposition": f'attachment; filename="{run_id}-{name}"',
                    "Cache-Control": "private, max-age=31536000, immutable"})
            except (OSError, ValueError) as exc:
                raise HTTPException(404, str(exc)) from exc
        if name in {"preview.jpg", "media.json"} or VIDEO_NAME.fullmatch(name):
            try:
                manifest = read_manifest(directory, run)
                allowed = {clip["file"] for clip in manifest["clips"]}
                if manifest.get("latest_frame"):
                    allowed.add("preview.jpg")
                if name != "media.json" and name not in allowed:
                    raise ValueError("画面尚未生成或视频未完成")
                path = artifact_path(directory, name)
                if not path.is_file():
                    raise ValueError("产物尚未生成")
                if name == "preview.jpg":
                    with path.open("rb") as stream:
                        frame = stream.read(MAX_PREVIEW_BYTES + 1)
                    if len(frame) > MAX_PREVIEW_BYTES:
                        raise ValueError("预览文件超出上限")
                    return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
                if name == "media.json":
                    return JSONResponse(manifest, headers={"Cache-Control": "no-store"})
                return FileResponse(path, media_type="video/mp4", filename=f"{run_id}-{name}",
                                    content_disposition_type="inline", headers={"Cache-Control": "private, max-age=31536000, immutable"})
            except (ValueError, OSError) as exc:
                raise HTTPException(404, str(exc)) from exc
        if name not in {"result.json", "spec.json", "worker.log", "policy.log"}:
            raise HTTPException(404, "产物不存在")
        try:
            path = artifact_path(directory, name)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        if not path.is_file():
            raise HTTPException(404, "产物尚未生成")
        return FileResponse(path, filename=f"{run_id}-{name}")

    @app.get("/api/settings")
    def settings():
        return manager.config()

    @app.put("/api/settings")
    def update_settings(settings: SettingsUpdate):
        generation_runtimes = {"generation-maniskill", "generation-mujoco", "generation-isaacsim"}
        allowed = set(ACTIVE_BENCHMARKS) | generation_runtimes
        for name, setting in settings.runtimes.items():
            if name not in allowed:
                raise HTTPException(422, f"未知运行时：{name}")
            if setting.python:
                executable = Path(setting.python).expanduser()
                if not executable.is_absolute() or not executable.is_file() or not executable.name.startswith("python") or not os.access(executable, os.X_OK):
                    raise HTTPException(422, f"{name} 需要存在且可执行的 Python 绝对路径")
                setting.python = str(executable.absolute())
            if setting.source_path:
                source = Path(setting.source_path).expanduser()
                if not source.is_dir():
                    raise HTTPException(422, f"{name} 源码目录不存在")
                setting.source_path = str(source.absolute())
        path = manager.directory / "settings.json"
        temp = path.with_suffix(".tmp")
        existing = manager.config()
        # Only runtimes are client-writable; retain other server-owned settings.
        updated = {**existing, **settings.model_dump()}
        # Older clients only edit benchmark runtimes; preserve generation paths
        # they cannot display. Sending an explicit empty setting restores defaults.
        for name, setting in existing.get("runtimes", {}).items():
            if name in generation_runtimes and name not in updated["runtimes"]:
                updated["runtimes"][name] = setting
        temp.write_text(encode(updated), encoding="utf-8")
        temp.replace(path)
        from .generation.catalog import probe as generation_probe
        generation_probe.cache_clear()
        generation.display.invalidate()
        with manager.cache_lock:
            manager.cached = None
            manager.cached_config = None
            manager.display_cached = None
            manager.inspection_checked_at = None
            manager.inspection_error = None
            manager.inspection_epoch += 1
        return manager.config()

    from .batches import install_routes
    install_routes(app, manager)

    dist = ROOT / "apps/web" / "dist"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        if not (dist / "index.html").exists():
            return JSONResponse({"detail": "前端尚未构建，请执行 scripts/setup/setup_local.sh", "api_docs": "/docs"}, status_code=503)
        return FileResponse(dist / "index.html")

    return app


app = create_app()
