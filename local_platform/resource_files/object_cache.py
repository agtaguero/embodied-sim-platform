"""Manage private request staging and collect only unreferenced resource-file bindings."""

from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

from fastapi import HTTPException
from local_platform.native.content import digest
from .gc import OBJECT_GC_SCHEMA, ResourceByteGC, now


class ResourceObjectCache:
    get = ResourceByteGC.get
    history = ResourceByteGC.history

    def __init__(self, files):
        self.repo = files.repository
        self.root = files.root

    def lease(self):
        # Published bytes use an immutable version. Requests own their private staging files.
        return nullcontext()

    def temporary_file(self, prefix):
        return NamedTemporaryFile(dir=self.root, prefix=prefix)

    @contextmanager
    def temporary_directory(self, prefix):
        with TemporaryDirectory(dir=self.root, prefix=prefix) as directory:
            yield Path(directory)

    def preview(self):
        with self.repo.transaction():
            rows = self.repo.db.execute("""
                SELECT d.sha256,d.artifact_id::text AS artifact_id,d.revision FROM sim_platform.domain_artifact_paths d
                WHERE d.project_id='default' AND d.path='resources/blobs/' || d.sha256
                AND NOT EXISTS(SELECT 1 FROM versions v, LATERAL jsonb_array_elements(v.document::jsonb #> '{data,files}') f
                    WHERE f->>'sha256'=d.sha256)
                AND NOT EXISTS(SELECT 1 FROM sim_platform.historical_artifact_refs h JOIN sim_platform.domain_authority a
                    ON a.source_id=h.source_id WHERE h.project_id=d.project_id AND h.legacy_path=d.path)
                ORDER BY d.path LIMIT 1001""").fetchall()
            if len(rows) > 1000:
                raise HTTPException(413, "单次回收预览超过 1000 个资源文件引用")
            plan = {"id": "rgc-" + uuid4().hex, "schema": OBJECT_GC_SCHEMA, "created_at": now(),
                    "status": "preview", "candidates": [dict(row) for row in rows], "storage": "versioned_object"}
            plan["sha256"] = digest(plan)
            self.repo.db.execute("INSERT INTO resource_byte_gc VALUES(?,?,?)", (plan["id"], plan["created_at"], json.dumps(plan)))
            return plan

    def execute(self, identifier, expected_sha):
        with self.repo.transaction():
            plan = self.get(identifier)
            if (not isinstance(plan, dict) or plan.get("id") != identifier
                    or plan.get("schema") != OBJECT_GC_SCHEMA or plan.get("storage") != "versioned_object"
                    or "root" in plan or "objects" in plan or plan.get("sha256") != expected_sha):
                raise HTTPException(409, "回收计划的范围或摘要已改变")
            if plan.get("status") == "completed":
                return plan
            if (plan.get("status") != "preview" or not isinstance(plan.get("candidates"), list)
                    or digest({k: v for k, v in plan.items() if k != "sha256"}) != expected_sha):
                raise HTTPException(409, "对象回收预览已改变，请重新预览")
            for file in plan["candidates"]:
                removed = self.repo.db.execute("SELECT sim_platform.retire_resource_blob('default',?,?,?)",
                                               (file["sha256"], file["artifact_id"], file["revision"])).fetchone()[0]
                if not removed:
                    raise HTTPException(409, "文件已被引用或版本已改变，请重新预览")
            plan.update(status="completed", removed_bindings=len(plan["candidates"]), removed_object_versions=0)
            self.repo.db.execute("UPDATE resource_byte_gc SET document=? WHERE id=?", (json.dumps(plan), identifier))
            return plan
