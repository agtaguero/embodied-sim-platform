"""Read-only media for an evaluation invocation or one exact retained attempt.

Native recordings are bound through the candidate/attempt ledger, then through
the media manifest. No directory scan adopts orphaned or unfinished recordings.
"""
from copy import deepcopy
import hashlib
import math
from pathlib import Path
import re
import sqlite3
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from local_platform.runs.media_api import artifact_path, read_manifest

MAX_OFFSET = 2**31 - 1
MAX_VIDEO_BYTES = 8 * 1024**2
LEGACY_REASON = "旧候选未记录所属运行；以下仅为执行流历史证据，不能归属于本次运行。"
_RW = re.compile(r"rw-(\d{1,10})-(\d{1,10})\Z")
_RC = re.compile(r"rc-([A-Za-z0-9_-]{1,240})\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _checked_file(folder, item, name):
    if (item.get("file") != name or type(item.get("size_bytes")) is not int
            or not 0 < item["size_bytes"] <= MAX_VIDEO_BYTES
            or not isinstance(item.get("sha256"), str) or not _SHA.fullmatch(item["sha256"])):
        raise ValueError("媒体文件引用无效")
    path = folder / name
    if folder.resolve() != folder or path.resolve() != path or path.is_symlink() or not path.is_file():
        raise ValueError("媒体文件路径无效或文件缺失")
    if path.stat().st_size != item["size_bytes"]:
        raise ValueError("媒体文件大小与证据不符")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    if digest.hexdigest() != item["sha256"]:
        raise ValueError("媒体文件摘要与证据不符")
    return path


class EvaluationMedia:
    def __init__(self, manager):
        self.manager = manager

    def _binding(self, run):
        benchmark = {"robotwin_native": "robotwin", "robocasa_native_stream": "robocasa"}.get(run.get("source_kind"))
        if benchmark is None:
            return None
        service = getattr(self.manager, benchmark + "_execution")
        identifier, stream = run[benchmark + "_execution_id"], run[benchmark + "_stream_id"]
        with self.manager.store.lock:
            linked = self.manager.store.db.execute(
                f"SELECT execution_id,stream_id FROM {benchmark}_stream_runs WHERE run_id=?", (run["id"],)).fetchone()
        if not linked or tuple(linked) != (identifier, stream):
            raise HTTPException(409, "运行与原生执行流的关联不一致")
        frozen = service._load(identifier)
        service._stream(frozen, stream)
        return benchmark, service, identifier, stream

    @staticmethod
    def _link(benchmark, execution, stream, case=None):
        query = {"execution": execution, "stream": stream, "area": "evidence" if case else "cases"}
        if case:
            query["candidate" if benchmark == "robotwin" else "attempt"] = case
        return f"#/evaluation/{benchmark}?" + urlencode(query)

    def _rw_rows(self, run, service, stream, offset, limit, selected=None):
        # Begin events, unlike the candidate's own rwc-* directory ID, carry
        # the outer invocation identity. Old events deliberately remain null.
        joined = (" FROM robotwin_admission_attempts a JOIN robotwin_admission_events e ON "
                  "e.stream_id=a.stream_id AND e.kind='candidate_started' AND "
                  "json_extract(e.document,'$.token.candidate_seed')=a.candidate_seed AND "
                  "json_extract(e.document,'$.token.attempt')=a.attempt WHERE a.stream_id=?")
        owner = "json_extract(e.document,'$.metadata.outer_run_id')"
        with service.ledger._connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*)" + joined + f" AND {owner}=?", (stream, run["id"])).fetchone()[0]
            scope, params = "run", (stream, run["id"])
            predicate = f" AND {owner}=?"
            if not total and run["status"] not in {"queued", "running"}:
                legacy = db.execute("SELECT COUNT(*)" + joined + f" AND {owner} IS NULL", (stream,)).fetchone()[0]
                if legacy:
                    scope, total, params, predicate = "stream", legacy, (stream,), f" AND {owner} IS NULL"
            if selected is not None:
                predicate += " AND a.candidate_seed=? AND a.attempt=?"
                params += selected
            rows = db.execute("SELECT a.*,e.document AS event_document,e.sha256 AS event_sha" + joined + predicate
                              + " ORDER BY a.candidate_seed,a.attempt LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                event = service.ledger._event_document({"document": item.pop("event_document"), "sha256": item.pop("event_sha")})
                token = {key: item[key] for key in ("stream_id", "candidate_seed", "attempt", "slot_index", "run_id")}
                if event.get("token") != token or event.get("metadata", {}).get("outer_run_id") != (run["id"] if scope == "run" else None):
                    raise ValueError("候选归属证据不一致")
                result.append(item)
        return scope, total, result

    def _rc_rows(self, run, service, stream, offset, limit, selected=None):
        with service.ledger._connection() as db:
            db.execute("BEGIN")
            where, params = " WHERE stream_id=? AND json_extract(document,'$.owner_id')=?", (stream, run["id"])
            total = db.execute("SELECT COUNT(*) FROM robocasa_attempts" + where, params).fetchone()[0]
            if selected is not None:
                where += " AND attempt_id=?"
                params += (selected,)
            rows = db.execute("SELECT attempt_id FROM robocasa_attempts" + where
                              + " ORDER BY begin_sequence LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
            result = [service.ledger._attempt(db, stream, row[0]) for row in rows]
            if any(item["owner_id"] != run["id"] for item in result):
                raise ValueError("案例归属证据不一致")
        return "run", total, result

    def _native_items(self, run, binding, offset, limit, selected=None):
        benchmark, service, execution, stream = binding
        if benchmark == "robotwin":
            scope, total, rows = self._rw_rows(run, service, stream, offset, limit, selected)
            items = [{"id": f"rw-{row['candidate_seed']}-{row['attempt']}", "label": f"位置 {row['slot_index'] + 1} · 尝试 {row['attempt']}",
                      "task_id": run["task_id"], "attempt": row["attempt"], "slot_index": row["slot_index"],
                      "status": row["outcome"] or row["status"], "success": None if row["success"] is None else bool(row["success"]),
                      "steps": row["returned_actions"], "scope": scope,
                      "detail_url": self._link(benchmark, execution, stream, f"{row['candidate_seed']}/{row['attempt']}")}
                     for row in rows]
        else:
            scope, total, rows = self._rc_rows(run, service, stream, offset, limit, selected)
            context = service.ledger.context(stream)
            if context["binding"]["execution_id"] != execution:
                raise ValueError("案例流关联不一致")
            items = []
            for row in rows:
                case = context["cases"][row["case_index"]]
                if case["case_id"] != row["case_id"]:
                    raise ValueError("案例标识与冻结任务不一致")
                items.append({"id": "rc-" + row["attempt_id"], "label": f"案例 {row['case_index'] + 1} · {case['task_id']}",
                              "task_id": case["task_id"], "attempt": None, "slot_index": case["episode_index"],
                              "status": row["outcome"] or row["status"], "success": row["success"] if row["completed"] else None,
                              "steps": row["steps"], "scope": scope,
                              "detail_url": self._link(benchmark, execution, stream, row["attempt_id"])})
        return scope, total, items, rows

    def list(self, run_id, offset=0, limit=20):
        if type(offset) is not int or not 0 <= offset <= MAX_OFFSET or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "媒体分页参数无效")
        run = self.manager.store.get(run_id)
        binding = self._binding(run)
        if binding is None:
            manifest = read_manifest(self.manager.directory / "runs" / run_id, run)
            rows = manifest["clips"]
            items = [{"id": f"episode-{clip['episode']:04d}", "label": f"回合 {clip['episode']}", "task_id": run.get("task_id"),
                      "attempt": None, "slot_index": clip["episode"] - 1, "status": manifest["status"], "success": None,
                      "steps": None, "scope": "run", "detail_url": None} for clip in rows[offset:offset + limit]]
            scope, total, link = "run", len(rows), None
        else:
            scope, total, items, _ = self._native_items(run, binding, offset, limit)
            link = self._link(binding[0], binding[2], binding[3])
        availability = "available" if total else "pending" if run["status"] in {"queued", "running"} else "not_recorded"
        if run.get("capture_mode", "none") == "none":
            availability = "disabled"
        reason = LEGACY_REASON if scope == "stream" else ("本次运行没有已登记的媒体案例。" if not total else None)
        return {"run_id": run_id, "benchmark_id": run.get("benchmark_id"), "scope": scope, "availability": availability,
                "reason": reason, "detail_url": link, "items": items, "total": total, "offset": offset, "limit": limit}

    def _selected(self, run, binding, case_id):
        match = (_RW if binding[0] == "robotwin" else _RC).fullmatch(case_id)
        if not match:
            raise HTTPException(404, "本次运行不存在此媒体案例")
        selected = tuple(map(int, match.groups())) if binding[0] == "robotwin" else match[1]
        _, _, items, rows = self._native_items(run, binding, 0, 1, selected)
        if not items:
            raise HTTPException(404, "媒体案例不属于本次运行")
        return items[0], rows[0]

    def _native_detail(self, run, binding, item, row, detail=None):
        benchmark, service, execution, stream = binding
        if benchmark == "robotwin":
            if detail is None:
                detail = service.candidate(execution, stream, row["candidate_seed"], row["attempt"])
            result = detail["result"] or {}
            metadata = result.get("metadata", {})
            if item["scope"] == "run" and result and metadata.get("outer_run_id") != run["id"]:
                raise ValueError("候选结果与开始记录的运行归属不一致")
            media = metadata.get("media")
            if not media or not media.get("manifest"):
                return detail["media"], media, None, None
            reference = media["manifest"]
            if reference not in result["references"]:
                raise ValueError("媒体清单未登记在候选账本")
            folder = service.directory / "streams" / stream / row["run_id"]
            if reference["path"] != str(folder / "media.json"):
                raise ValueError("媒体清单不属于当前候选")
            import json
            manifest = json.loads(service._candidate_bytes(reference, folder, maximum=1024**2))
        else:
            if detail is None:
                detail = service.attempt(execution, stream, row["attempt_id"])
            attempt = detail["attempt"]
            media = attempt["metadata"].get("media")
            if not media or not media.get("manifest"):
                return detail["media"], media, None, None
            reference = media["manifest"]
            expected = f"{stream}/{row['attempt_id']}/media.json"
            if (reference not in attempt["references"] or reference["path"] != expected
                    or attempt["metadata"]["roles"].get("media") != expected):
                raise ValueError("媒体清单未登记在案例账本")
            from local_platform.robocasa_execution.service import _store
            root = service.directory / "streams" / stream
            manifest = _store(root).read_json(reference)
            folder = root / stream / row["attempt_id"]
        if (manifest.get("schema") != "native-evaluation-media.v1" or manifest.get("outer_run_id") != run["id"]
                or manifest.get("mode") != "video" or manifest.get("status") not in {"complete", "interrupted", "error"}
                or type(manifest.get("partial")) is not bool):
            raise ValueError("媒体清单的格式或运行归属不一致")
        return detail["media"], media, manifest, folder

    def detail(self, run_id, case_id, *, file_name=None):
        run = self.manager.store.get(run_id)
        binding = self._binding(run)
        if binding is None:
            directory = self.manager.directory / "runs" / run_id
            manifest = read_manifest(directory, run)
            clip = next((c for c in manifest["clips"] if case_id == f"episode-{c['episode']:04d}"), None)
            if clip is None:
                raise HTTPException(404, "本次运行不存在此视频回合")
            if file_name is not None:
                if file_name != clip["file"]:
                    raise HTTPException(404, "录像不存在")
                return artifact_path(directory, file_name)
            return {"id": case_id, "label": f"回合 {clip['episode']}", "scope": "run", "detail_url": None,
                    "images": [], "videos": [{**clip, "name": clip["file"], "status": manifest["status"],
                        "url": f"/api/runs/{run_id}/artifacts/{clip['file']}"}], "metadata": {},
                    "availability": "available", "reason": None}
        item, row = self._selected(run, binding, case_id)
        base = f"/api/runs/{run_id}/evaluation-media/cases/{case_id}"
        return self._render_native(run, binding, item, row, base, file_name=file_name)

    def native_case(self, benchmark, execution, stream, case_id, *, file_name=None):
        """Read an exact retained attempt without requiring its outer run row.

        The execution, ledger and sealed artifacts remain authoritative after a
        completed run is deleted. Never select the stream's most recent attempt.
        """
        if benchmark not in {"robotwin", "robocasa"}:
            raise HTTPException(404, "此基准没有此类案例媒体")
        match = (_RW if benchmark == "robotwin" else _RC).fullmatch(case_id)
        if not match:
            raise HTTPException(404, "案例标识无效")
        service = getattr(self.manager, benchmark + "_execution")
        frozen = service._load(execution)
        configuration = service._stream(frozen, stream)
        if benchmark == "robotwin":
            seed, attempt = map(int, match.groups())
            detail = service.candidate(execution, stream, seed, attempt)
            owner = detail["events"][0].get("metadata", {}).get("outer_run_id")
        else:
            detail = service.attempt(execution, stream, match[1])
            owner = detail["attempt"]["owner_id"]
        if not owner:
            if file_name is not None:
                raise HTTPException(404, "历史案例没有已登记的录像归属")
            row = detail["attempt"]
            return {"id": case_id, "label": "历史案例", "scope": "stream", "detail_url": None,
                    "task_id": configuration.get("task_id", ""), "attempt": row.get("attempt"),
                    "slot_index": row.get("slot_index"), "status": row["outcome"] or row["status"],
                    "success": None if row["success"] is None else bool(row["success"]),
                    "steps": row.get("returned_actions"),
                    "images": detail["media"], "videos": [], "metadata": {},
                    "availability": "not_recorded", "reason": LEGACY_REASON}
        # This is ledger ownership context, not a reconstructed live run. The
        # original capture setting is unknown when its run row has been removed.
        context = {"id": owner, "task_id": configuration.get("task_id"),
                   "status": "running" if detail["attempt"]["status"] == "running" else "succeeded"}
        binding = benchmark, service, execution, stream
        item, row = self._selected(context, binding, case_id)
        base = f"/api/native-evaluation-media/{benchmark}/{execution}/streams/{stream}/cases/{case_id}"
        return self._render_native(context, binding, item, row, base, file_name=file_name, detail=detail)

    def _render_native(self, run, binding, item, row, base, *, file_name=None, detail=None):
        response = {**item, "images": [], "videos": [], "metadata": {}, "availability": "not_recorded", "reason": None}
        try:
            images, media, manifest, folder = self._native_detail(run, binding, item, row, detail)
            response["images"] = [{"name": image["name"], "url": image["url"]} for image in images]
            response["metadata"] = {"capture_mode": run.get("capture_mode"), "recording_status": (media or {}).get("status")}
            if manifest is not None:
                clips = manifest.get("clips")
                if not isinstance(clips, list) or len(clips) > 1:
                    raise ValueError("每个原生尝试最多登记一个录像")
                for clip in clips:
                    if (clip.get("episode") != 1 or type(clip.get("frames")) is not int or not 1 <= clip["frames"] <= 100001
                            or any(type(clip.get(k)) not in (int, float) or not math.isfinite(clip[k]) or clip[k] <= 0
                                   for k in ("fps", "duration_seconds", "width", "height"))
                            or clip["fps"] > 240 or clip["width"] > 1920 or clip["height"] > 1080
                            or abs(clip["frames"] / clip["fps"] - clip["duration_seconds"]) > 0.1):
                        raise ValueError("录像帧数、尺寸或时间不一致")
                    path = _checked_file(folder, clip, "episode-0001.mp4")
                    if file_name == clip["file"]:
                        return path
                    response["videos"].append({**{key: clip[key] for key in ("frames", "fps", "duration_seconds", "width", "height", "sha256", "size_bytes")},
                        "name": clip["file"], "status": "interrupted" if manifest["partial"] else "complete",
                        "url": f"{base}/videos/{clip['file']}"})
                response["metadata"].update(camera=manifest.get("camera"), partial=manifest["partial"])
                if manifest.get("latest_frame"):
                    frame = manifest["latest_frame"]
                    if (frame.get("episode") != 1 or type(frame.get("step")) is not int or not 0 <= frame["step"] <= 20000
                            or type(frame.get("sequence")) is not int or not 1 <= frame["sequence"] <= 100001):
                        raise ValueError("原生录像预览位置无效")
                    path = _checked_file(folder, frame, "preview.jpg")
                    if file_name == "preview.jpg":
                        return path
                    response["images"].append({"name": "video_preview", "url": f"{base}/preview"})
            if file_name is not None:
                raise HTTPException(404, "已登记的录像文件不存在")
            if (media or {}).get("status") == "error" or (manifest or {}).get("status") == "error":
                response.update(availability="error", reason="本次录像失败；保留已经登记的可用画面。")
            elif response["videos"] or response["images"]:
                response.update(availability="available", reason=LEGACY_REASON if item["scope"] == "stream" else None)
            elif run.get("capture_mode") == "none":
                response.update(availability="disabled", reason="本次运行未启用画面采集。")
            elif row.get("status") == "running":
                response.update(availability="pending", reason="此案例的媒体尚未完成登记。")
            else:
                response["reason"] = "此历史案例未录制可回放的视频。"
            return response
        except HTTPException as exc:
            if exc.status_code == 404 and file_name is not None:
                raise
            if file_name is not None:
                raise HTTPException(409, "媒体证据不可用或完整性校验失败") from exc
            return {**response, "images": [], "videos": [], "availability": "error", "reason": "媒体证据不可用或完整性校验失败。"}
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            if file_name is not None:
                raise HTTPException(409, "媒体证据不可用或完整性校验失败") from exc
            return {**response, "images": [], "videos": [], "availability": "error", "reason": "媒体证据不可用或完整性校验失败。"}


def mount_evaluation_media_api(app, manager):
    service = EvaluationMedia(manager)
    router = APIRouter(prefix="/api/runs/{run_id}/evaluation-media")

    @router.get("")
    def index(run_id: str, offset: int = Query(0, ge=0, le=MAX_OFFSET), limit: int = Query(20, ge=1, le=100)):
        try:
            return JSONResponse(service.list(run_id, offset, limit), headers={"Cache-Control": "no-store"})
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "媒体案例索引完整性校验失败") from exc

    @router.get("/cases/{case_id}")
    def case(run_id: str, case_id: str):
        try:
            return JSONResponse(service.detail(run_id, case_id), headers={"Cache-Control": "no-store"})
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "媒体案例归属校验失败") from exc

    @router.get("/cases/{case_id}/videos/{name}")
    def video(run_id: str, case_id: str, name: str):
        if name != "episode-0001.mp4":
            raise HTTPException(404, "录像名称无效")
        try:
            path = service.detail(run_id, case_id, file_name=name)
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "媒体案例归属校验失败") from exc
        return FileResponse(path, media_type="video/mp4",
                            filename=f"{run_id}-{case_id}-{name}", content_disposition_type="inline",
                            headers={"Cache-Control": "no-store"})

    @router.get("/cases/{case_id}/preview")
    def preview(run_id: str, case_id: str):
        try:
            path = service.detail(run_id, case_id, file_name="preview.jpg")
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "媒体案例归属校验失败") from exc
        return FileResponse(path, media_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    app.include_router(router)

    native = APIRouter(prefix="/api/native-evaluation-media/{benchmark}/{execution}/streams/{stream}/cases/{case_id}")
    Benchmark = Literal["robotwin", "robocasa"]

    @native.get("")
    def native_case(benchmark: Benchmark, execution: str, stream: str, case_id: str):
        try:
            value = service.native_case(benchmark, execution, stream, case_id)
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "案例媒体归属校验失败") from exc
        return JSONResponse(value, headers={"Cache-Control": "no-store"})

    @native.get("/videos/{name}")
    def native_video(benchmark: Benchmark, execution: str, stream: str, case_id: str, name: str):
        if name != "episode-0001.mp4":
            raise HTTPException(404, "录像名称无效")
        try:
            path = service.native_case(benchmark, execution, stream, case_id, file_name=name)
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "案例媒体归属校验失败") from exc
        return FileResponse(path, media_type="video/mp4", filename=f"{case_id}-{name}",
                            content_disposition_type="inline", headers={"Cache-Control": "no-store"})

    @native.get("/preview")
    def native_preview(benchmark: Benchmark, execution: str, stream: str, case_id: str):
        try:
            path = service.native_case(benchmark, execution, stream, case_id, file_name="preview.jpg")
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "案例媒体归属校验失败") from exc
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    app.include_router(native)
    return service
