"""Explicit custom-resource evaluation routes; never extend the official task catalog."""
import hashlib
from pathlib import Path

from fastapi import Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from .models import ResourceEvaluationRequest
from .service import SOURCE


def mount_resource_evaluation_api(app, service):
    @app.get("/api/resource-evaluation/options")
    def options():
        return service.options()

    @app.post("/api/resource-evaluation/preview")
    def preview(request: ResourceEvaluationRequest):
        return service.preview(request.model_dump(mode="json"))

    @app.get("/api/resource-evaluation/plans")
    def plans():
        with service.store.lock:
            rows = service.store.db.execute("SELECT id FROM evaluation_plans WHERE json_extract(payload,'$.source_kind')=? ORDER BY created_at DESC LIMIT 30", (SOURCE,)).fetchall()
        return {"items": [service.get_plan(row[0]) for row in rows]}

    @app.post("/api/resource-evaluation/plans", status_code=201)
    def create(request: ResourceEvaluationRequest, idempotency_key: str | None = Header(default=None),
               prefer: str | None = Header(default=None)):
        if service.plan_checks is not None and "respond-async" in {p.strip().lower() for p in (prefer or "").split(",")}:
            value = service.plan_checks.submit(request.model_dump(mode="json"), idempotency_key)
            if value.get("kind") != "resource_plan_check":
                return value
            return JSONResponse(value, status_code=202, headers={"Preference-Applied": "respond-async",
                "Location": "/api/resource-evaluation/plan-checks/" + value["id"]})
        return service.create_plan(request.model_dump(mode="json"), idempotency_key)

    @app.get("/api/resource-evaluation/plan-checks")
    def checks(version_id: str):
        return {"items": service.plan_checks.recent(version_id) if service.plan_checks is not None else []}

    @app.get("/api/resource-evaluation/plan-checks/{identifier}")
    def check(identifier: str):
        if service.plan_checks is None:
            raise HTTPException(404, "固定实例计划校验不存在")
        return service.plan_checks.get(identifier)

    @app.get("/api/resource-evaluation/plans/{plan_id}")
    def plan(plan_id: str):
        return service.get_plan(plan_id)

    @app.post("/api/resource-evaluation/plans/{plan_id}/execute", status_code=202)
    def execute(plan_id: str, idempotency_key: str | None = Header(default=None)):
        return service.execute_plan(plan_id, idempotency_key)

    @app.post("/api/resource-evaluation/plans/{plan_id}/resume", status_code=202)
    def resume(plan_id: str):
        return service.resume(plan_id)

    @app.post("/api/resource-evaluation/plans/{plan_id}/archive")
    def archive(plan_id: str):
        return service.archive(plan_id)

    @app.get("/api/resource-evaluation/batches/{batch_id}")
    def batch(batch_id: str):
        return service.batch(batch_id)

    @app.post("/api/resource-evaluation/batches/{batch_id}/cancel")
    def cancel(batch_id: str):
        return service.cancel(batch_id)

    @app.get("/api/resource-evaluation/runs/{run_id}/artifacts/{name}")
    def artifact(run_id: str, name: str):
        run = service.store.get(run_id)
        if run.get("source_kind") != SOURCE or run["status"] not in {"succeeded", "failed"}:
            raise HTTPException(404, "固定实例评估产物尚未完成")
        episode = ((run.get("result") or {}).get("episodes") or [{}])[0]
        entries = [episode.get("trace", {}), *service._image_entries(episode.get("images", {}))]
        item = next((entry for entry in entries if entry.get("path") == name), None)
        if item is None or Path(name).name != name or name.startswith("."):
            raise HTTPException(404, "固定实例评估产物不存在")
        path = service.manager.directory / "runs" / run_id / name
        if (path.is_symlink() or not path.is_file() or path.stat().st_size != item.get("size_bytes") or
                path.stat().st_size > 16 * 1024**2 or hashlib.sha256(path.read_bytes()).hexdigest() != item.get("sha256")):
            raise HTTPException(409, "评估产物文件与冻结结果不一致")
        media_type = "image/png" if name.endswith(".png") else "application/x-ndjson"
        return FileResponse(path, media_type=media_type, filename=name, content_disposition_type="inline")
