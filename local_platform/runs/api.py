"""Run submission, history, logs and bounded artifact reads."""
from __future__ import annotations

import hashlib
from typing import Literal
from urllib.parse import quote
from fastapi import Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from local_platform.runs.media_api import MAX_PREVIEW_BYTES, VIDEO_NAME, artifact_path, read_manifest
from local_platform.persistence.business_queue import with_dispatch_receipt
from .history import grouped_history_page
from .live_episodes import live_video
from .models import RunCreate
from .presentation import native_attempt_path, present_native_run, present_run
from .robocasa_evidence import robocasa_video_response
from .robocasa_observations import observations


def restore_archived_episodes(files, directory, run):
    if (files is not None and run.get("source_kind") == "robocasa_serial_native" and
            run["status"] != "queued" and not (run.get("result") or {}).get("cases")):
        native = directory / run["id"] / "native"
        files.hydrate(native / "request.json")
        files.hydrate(native / "evals_1.5" / "pretrain", tree=True)


def mount_run_queries(app, store, directory, *, domain_files=None, capacity=None, cleanup_pending=None):
    @app.get("/api/runs")
    def runs(page: int = Query(default=1, ge=1), page_size: int = Query(default=200, ge=1, le=200),
             status: Literal["all", "queued", "running", "succeeded", "failed", "cancelled"] = "all",
             query: str = Query(default="", max_length=300), group_batches: bool = False):
        repository = store()
        records = (grouped_history_page(repository, page, page_size, status, query) if group_batches
                   else repository.page(page, page_size, status, query))
        root = directory / "runs"
        items = []
        for row in records["items"]:
            if row.get("record_kind") != "batch":
                restore_archived_episodes(domain_files, root, row)
                row = present_native_run(row, root, domain_files=domain_files)
            items.append(row)
        return {**records, "items": items}

    @app.get("/api/runs/{run_id}")
    def run(run_id: str):
        record = store().get(run_id)
        restore_archived_episodes(domain_files, directory / "runs", record)
        if domain_files is not None and record.get("source_kind") == "protocol_cases":
            for episode in (record.get("result") or {}).get("episodes") or []:
                trace = (episode.get("trace") or {}).get("path") if isinstance(episode, dict) else None
                if isinstance(trace, str) and trace not in {".", ".."} and "/" not in trace and chr(92) not in trace:
                    domain_files.hydrate(directory / "runs" / record["id"] / trace)
        view = present_run(record, directory / "runs", domain_files=domain_files)
        if cleanup_pending and view.get("native_attempt_path") and record["status"] in {"failed", "cancelled", "succeeded"}:
            view["cleanup_pending"] = cleanup_pending(run_id)
        return with_dispatch_receipt(view, capacity, "run")


    @app.get("/api/runs/{run_id}/live-videos/{sequence}/{camera}")
    def live_episode_video(run_id: str, sequence: int, camera: str):
        record = store().get(run_id)
        attempt = native_attempt_path(record)
        if not attempt or not 0 <= sequence < record["episodes"]:
            raise HTTPException(404, "没有对应的原生回合")
        cases = (record.get("result") or {}).get("cases") or []
        if cases and sequence < len(cases):
            case_id = quote(cases[sequence]["case_id"], safe="")
            return RedirectResponse(f"/api{attempt}/cases/{case_id}/videos/{quote(camera, safe='')}")
        try:
            return live_video(directory / "runs", record, sequence, camera, domain_files=domain_files)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error


    @app.get("/api/runs/{run_id}/logs")
    def logs(run_id: str, cursor: int = 0):
        return store().logs(run_id, cursor)


def mount_runs_api(app, manager):
    domain_files = getattr(manager, "domain_files", None)
    mount_run_queries(app, lambda: manager.store, manager.directory, domain_files=domain_files,
                      capacity=getattr(manager, "compute_lock", None), cleanup_pending=getattr(manager, "cleanup_pending", None))

    @app.post("/api/runs", status_code=202)
    def submit(spec: RunCreate, idempotency_key: str | None = Header(default=None)):
        if spec.model_id is not None or spec.purpose == "model_evaluation" or spec.policy_id == "registered_model":
            raise HTTPException(422, "模型评测请通过固定方案冻结执行；运行接口仅用于环境检查")
        return with_dispatch_receipt(manager.submit(spec, idempotency_key), getattr(manager, "compute_lock", None), "run")


    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: str):
        return manager.delete(run_id)


    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str):
        return manager.cancel(run_id)


    @app.get("/api/runs/{run_id}/robocasa-videos/{task_id}/{episode_index}")
    def robocasa_video(run_id: str, task_id: str, episode_index: int):
        run = manager.store.get(run_id)
        if run.get("source_kind") != "robocasa_serial_native":
            raise HTTPException(404, "本次运行没有 RoboCasa 回合录像")
        # A streamed clip may have become published since the browser listed it.
        cases = (run.get("result") or {}).get("cases") or []
        if cases:
            for case in cases:
                if case["task_id"] == task_id and case["episode_index"] == episode_index:
                    path = native_attempt_path(run)
                    return RedirectResponse(f"/api{path}/cases/{quote(case['case_id'], safe='')}/videos/agentview_left")
            raise HTTPException(404, "此回合没有已发布录像")
        try:
            restore_archived_episodes(domain_files, manager.directory / "runs", run)
            return robocasa_video_response(manager.directory / "runs" / run_id, run, task_id, episode_index)
        except (ValueError, OSError) as exc:
            raise HTTPException(404, "此回合没有可播放的原生录像") from exc


    @app.get("/api/runs/{run_id}/media")
    def media(run_id: str):
        run = manager.store.get(run_id)
        try:
            data = read_manifest(manager.directory / "runs" / run_id, run, domain_files=domain_files)
        except (ValueError, OSError) as exc:
            data = {"mode": run.get("capture_mode", "none"), "status": "error",
                    "frame_count": 0, "clips": [], "error": f"媒体记录不可用：{exc}"}
        return JSONResponse(data, headers={"Cache-Control": "no-store"})


    @app.get("/api/runs/{run_id}/observations")
    def native_observations(run_id: str, sequence_index: int | None = Query(default=None, ge=0),
                            include_preview: bool = False):
        run = manager.store.get(run_id)
        if run.get("source_kind") != "robocasa_serial_native":
            raise HTTPException(404, "本次运行没有 RoboCasa 原生观测")
        if domain_files is not None:
            native = manager.directory / "runs" / run_id / "native"
            domain_files.hydrate(native / "request.json")
            domain_files.hydrate(native / "observations", tree=True)
        data = observations(manager.directory / "runs" / run_id, run, sequence_index, include_preview=include_preview)
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})


    @app.get("/api/runs/{run_id}/artifacts/{name}")
    def artifact(run_id: str, name: str):
        run = manager.store.get(run_id)
        directory = manager.directory / "runs" / run_id
        if (domain_files is not None and
                (name in {"policy-actions.jsonl", "preview.jpg", "media.json", "result.json", "spec.json",
                          "worker.log", "policy.log"} or VIDEO_NAME.fullmatch(name))):
            if not domain_files.hydrate(directory / name):
                raise HTTPException(404, "产物尚未生成")
        if name == "policy-actions.jsonl":
            from local_platform.evaluation.limits import MAX_ACTION_TRACE_BYTES
            trace = ((run.get("result") or {}).get("provenance") or {}).get("action_trace")
            if (run["status"] != "succeeded" or not isinstance(trace, dict)
                    or trace.get("file") != name or trace.get("schema") not in {
                        "libero-executed-actions.v1", "model-executed-actions.v3"}):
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
                manifest = read_manifest(directory, run, domain_files=domain_files)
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
