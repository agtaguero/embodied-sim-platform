"""Read-only platform overview and explicit settings updates."""
from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path
from fastapi import HTTPException, Request, Response
from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS
from local_platform.version import VERSION
from local_platform.installation_paths import installation_path, runtime_settings_paths
from local_platform.runs.constants import ROOT
from local_platform.runs.codec import encode
from .models import SettingsUpdate


def mount_platform_api(app, manager, generation):
    # Serializes the settings read-modify-write so concurrent saves cannot interleave.
    settings_lock = threading.Lock()

    @app.get("/api/health")
    def health():
        if getattr(manager.compute_lock, "public_admission", False) is True:
            return {"status": "ok", "version": VERSION, "mode": "cluster"}
        return {"status": "ok", "version": VERSION, "mode": "local", "data_dir": str(manager.directory)}


    @app.get("/api/overview")
    def overview():
        catalog, system = manager.inspect_display()
        runs = manager.store.list(limit=5)
        return {"system": system, "benchmarks": catalog, "runs": runs,
                "summary": {**manager.store.summary(),
                            "available_benchmarks": sum(any(b["available"] for b in x["backends"]) for x in catalog)}}


    @app.get("/api/benchmarks")
    def benchmarks(refresh: bool = False):
        catalog, info = manager.inspect_display(refresh)
        if info.get("hardware_scope") == "controller":
            return {"items": catalog, "runtime_inspection": info["runtime_inspection"]}
        return {"items": catalog}


    @app.get("/api/system")
    def system(response: Response, refresh: bool = False):
        info = manager.inspect_display(refresh)[1]
        if (refresh and info["runtime_inspection"]["refreshing"]
                and (info["runtime_inspection"].get("task_id") or info.get("hardware_scope") == "controller")):
            response.status_code = 202
        return info


    @app.get("/api/settings")
    def settings():
        return runtime_settings_paths(manager.config(), ROOT, portable=True)


    @app.put("/api/settings")
    @app.patch("/api/settings")
    def update_settings(settings: SettingsUpdate, request: Request):
        if getattr(manager.compute_lock, "public_admission", False) is True:
            raise HTTPException(409, "集群运行环境由部署方的镜像与 profile 配置")
        generation_runtimes = {"generation-maniskill", "generation-mujoco", "generation-isaacsim"}
        allowed = set(ACTIVE_BENCHMARKS) | generation_runtimes
        for name, setting in settings.runtimes.items():
            if name not in allowed:
                raise HTTPException(422, f"未知运行时：{name}")
            if setting.python:
                try:
                    executable = Path(installation_path(Path(setting.python).expanduser(), ROOT))
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                if not executable.is_absolute() or not executable.is_file() or not executable.name.startswith("python") or not os.access(executable, os.X_OK):
                    raise HTTPException(422, f"{name} 需要存在且可执行的 Python 路径")
                setting.python = str(executable.absolute())
            if setting.source_path:
                try:
                    source = Path(installation_path(Path(setting.source_path).expanduser(), ROOT))
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                if not source.is_dir():
                    raise HTTPException(422, f"{name} 源码目录不存在")
                setting.source_path = str(source.absolute())
        path = manager.directory / "settings.json"
        with settings_lock:
            existing = manager.config()
            previous = existing.get("runtimes", {})
            if request.method == "PATCH":
                runtimes = previous.copy()
                for name, setting in settings.runtimes.items():
                    entry = runtimes.get(name, {})
                    fields = dict(entry) if isinstance(entry, dict) else {"python": entry}
                    for key, value in setting.model_dump(exclude_unset=True).items():
                        if value:
                            fields[key] = value
                        else:
                            fields.pop(key, None)
                    if fields:
                        runtimes[name] = fields
                    else:
                        runtimes.pop(name, None)
            else:
                # Older PUT clients replace benchmark settings and may omit generation runtimes.
                runtimes = {name: value for name, value in previous.items() if name in generation_runtimes}
                runtimes.update(settings.model_dump()["runtimes"])
            updated = runtime_settings_paths({**existing, "runtimes": runtimes}, ROOT, portable=True)
            temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
            try:
                temp.write_text(encode(updated), encoding="utf-8")
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        from local_platform.generation.catalog import probe as generation_probe
        generation_probe.cache_clear()
        generation.display.invalidate()
        with manager.cache_lock:
            manager.cached = None
            manager.cached_config = None
            manager.display_cached = None
            manager.inspection_checked_at = None
            manager.inspection_error = None
            manager.inspection_epoch += 1
        return runtime_settings_paths(manager.config(), ROOT, portable=True)
