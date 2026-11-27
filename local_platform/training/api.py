"""Project-local training admission and published-result reads on the v2 ledger."""
import json
from hashlib import sha256
from uuid import UUID

from fastapi import Header, HTTPException

from local_platform.cluster_execution.api import TaskCommand, invoke
from local_platform.cluster_execution.artifacts import file_identity
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.models import document_digest
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.persistence.business_queue import BusinessQueue, admission_errors, public_submission
from .archive import inventory
from .contracts import HANDLER, SCOPE, TrainingRequest

FILES = {"checkpoint.pt", "report.json", "worker.log"}


class TrainingService:
    def __init__(self, generation):
        self.generation = generation

    def runner(self):
        cluster = getattr(self.generation.manager, "cluster_execution", None)
        if (cluster is None or cluster.executor.configuration.artifact_backend != "s3"
                or not hasattr(cluster.executor.store, "unit_of_work")):
            raise HTTPException(503, "模型训练需要已配置的 Kubernetes、PostgreSQL 和版本化对象存储")
        return RemoteWorkerRunner(cluster)

    def source(self, dataset_id, export_id):
        archive, metadata = self.generation.training_export(export_id)
        if metadata["dataset_id"] != dataset_id or metadata["format"] != "lerobot_v3":
            raise HTTPException(422, "请选择当前数据集已验证的 LeRobot v3 导出编号")
        info = inventory(archive)
        if info["report"]["dataset_sha256"] != metadata["dataset_sha256"]:
            raise ValueError("导出来源与数据集版本不一致")
        files = self.generation.domain_files
        rows = files.lookup(files.name(archive)) if files is not None else []
        if len(rows) != 1:
            raise HTTPException(409, "训练导出尚未绑定可恢复的确切对象版本")
        row = rows[0]
        fixed = {"dataset_id": dataset_id, "dataset_sha256": metadata["dataset_sha256"],
                 "export_id": export_id, **file_identity(archive),
                 "artifact_ref": artifact_ref("default", row["artifact_id"], row["revision"]),
                 "artifact_path": row["file_path"]}
        revision = files.store.resolve("default", fixed["artifact_ref"])
        entry = next(item for item in revision["files"] if item["path"] == row["file_path"])
        fixed["version_id"] = entry["version_id"]
        if fixed["sha256"] != row["sha256"] or fixed["size_bytes"] != row["size_bytes"]:
            raise ValueError("训练导出与固定对象版本的字节不一致")
        return archive, info, fixed

    def options(self, dataset_id, export_id):
        runner = self.runner()
        profile = runner.executor.resolve_profile(SCOPE, HANDLER)
        if profile.resources.gpu_count:
            raise ValueError("当前最小训练器使用 CPU，请配置无 GPU 的独立训练资源 profile")
        _archive, source, fixed = self.source(dataset_id, export_id)
        return {"trainer": "state-bc-mlp", "input_identity": fixed,
                "observation_keys": source["observation_keys"], "action_keys": source["action_keys"],
                "robot_control": source["profile"], "frames": source["report"]["frames"],
                "episodes": source["report"]["episodes"], "resources": profile.resources.to_dict(),
                "image_digest": profile.image, "profile_sha256": profile.sha256,
                "scope": "数值观测行为克隆；不训练视觉策略，不代表机器人任务成功率"}

    def submit(self, request, key):
        runner = self.runner()
        store = runner.executor.store
        body = request.model_dump()
        source_id = "training-" + sha256(key.encode()).hexdigest()
        # Replay must remain possible after queue closure or deployment profile changes.
        with store.unit_of_work(read_only=True):
            previous = store.db.execute("SELECT id,spec FROM tasks WHERE project_id='default' AND scope=%s AND source_id=%s",
                                        (SCOPE, source_id)).fetchone()
        if previous:
            spec = json.loads(previous["spec"])
            if spec["payload"]["invocation"]["request"]["training"] != body:
                raise HTTPException(409, "同一训练幂等键已用于其他参数")
            return self.get(previous["id"])
        profile = runner.executor.resolve_profile(SCOPE, HANDLER)
        if profile.resources.gpu_count:
            raise ValueError("当前最小训练器使用 CPU，请配置无 GPU 的独立训练资源 profile")
        archive, source, fixed = self.source(request.dataset_id, request.export_id)
        if (not set(request.observation_keys) <= set(source["observation_keys"])
                or request.action_key not in source["action_keys"]):
            raise ValueError("请选择导出实际提供的数值观测和动作字段")
        invocation = {"request": {"archive": {"$input": "dataset.zip"}, "output": {"$output": "model"},
                                  "training": body, "input_identity": fixed},
                      "result_path": {"$output": "response.json"}}
        with public_submission(), admission_errors(), BusinessQueue(store).reserve("task:" + SCOPE, source_id,
                queue_wait_seconds=profile.budget("queue_wait_seconds", None)):
            frozen = runner.freeze_object_request(HANDLER, invocation, profile, {"dataset.zip": archive})
            receipt = store.accept_task(SCOPE, source_id, document_digest([SCOPE, key]), frozen)
        return self.get(receipt["task_id"])

    def _task(self, task_id):
        runner = self.runner()
        store = runner.executor.store
        detail = store.task_detail(task_id, project="default")
        if detail["scope"] != SCOPE:
            raise HTTPException(404, "训练任务不存在")
        with store.unit_of_work(read_only=True):
            task = store.db.execute("SELECT spec FROM tasks WHERE id=%s AND project_id='default' AND scope=%s",
                                   (task_id, SCOPE)).fetchone()
        if not task:
            raise HTTPException(404, "训练任务不存在")
        spec = json.loads(task["spec"])
        if spec["handler"] != HANDLER:
            raise HTTPException(404, "训练任务不存在")
        return runner, detail, spec

    def _result(self, runner, detail, *, failure=False):
        failed = failure and detail["status"] == "FAILED" and detail.get("failure_diagnostic")
        if not failed and (detail["status"] != "SUCCEEDED" or detail["desired_state"] != "RUN"):
            raise HTTPException(409, "训练产物尚未完成发布和回收")
        attempt = runner.executor.store.get(detail["current_attempt_id"])
        return runner.verify(RemoteHandle(runner, attempt), attempt, allow_failure=bool(failed))

    def get(self, task_id):
        runner, detail, spec = self._task(task_id)
        request = spec["payload"]["invocation"]["request"]
        result = {**detail, "training": request["training"], "input_identity": request["input_identity"],
                  "resources": spec["requirements"], "image_digest": spec["image_digest"],
                  "profile_sha256": spec["profile_sha256"], "status_url": "/api/trainings/" + task_id}
        if detail["status"] == "SUCCEEDED" or detail.get("failure_diagnostic"):
            with self._result(runner, detail, failure=True) as verified:
                if detail["status"] == "SUCCEEDED":
                    result["report"] = verified.json("model/report.json", 1024**2)
                ref = verified.attempt["result"]["artifact_ref"]
                candidate = detail["current_attempt_id"] if detail["status"] == "FAILED" else None
                manifest = runner.executor.artifacts.resolve("default", ref, candidate=candidate)
                result["artifact_ref"] = ref
                result["files"] = [{"name": name, "download_url": "/api/trainings/" + task_id + "/files/" + name,
                                    **{key: row[key] for key in ("sha256", "size_bytes", "version_id")}}
                                   for name in sorted(FILES if detail["status"] == "SUCCEEDED" else {"worker.log"})
                                   for row in manifest["files"] if row["path"] == self.output_name(name)]
        return result

    @staticmethod
    def output_name(name):
        if name not in FILES:
            raise HTTPException(404, "训练文件不存在")
        return name if name == "worker.log" else "model/" + name

    def recent(self, dataset_id):
        runner = self.runner()
        store = runner.executor.store
        with store.unit_of_work(read_only=True):
            rows = store.db.execute("""SELECT id FROM tasks WHERE project_id='default' AND scope=%s
                AND spec::jsonb #>> '{payload,invocation,request,training,dataset_id}'=%s
                ORDER BY created_at DESC,id DESC LIMIT 20""", (SCOPE, dataset_id)).fetchall()
        return {"items": [self.get(row["id"]) for row in rows]}

    def download(self, task_id, name):
        from local_platform.data_assets.rollout_api import LeasedStreamingResponse
        from local_platform.downloads import attachment
        member = self.output_name(name)
        runner, detail, _ = self._task(task_id)
        verified = self._result(runner, detail, failure=name == "worker.log")
        try:
            row = verified.file_row(member)
            stream = verified.chunks(member)
            return LeasedStreamingResponse(stream, media_type="application/octet-stream", headers={
                "Content-Length": str(row["size_bytes"]), "ETag": '"' + row["sha256"] + '"',
                "Content-Disposition": attachment(task_id + "." + name)})
        except BaseException:
            verified.close()
            raise

    def cancel(self, task_id, command, key):
        runner, _, _ = self._task(task_id)
        return runner.executor.store.request_cancel(task_id, project="default", actor="team", key=key,
                  expected_revision=command.expected_revision, orchestrated_stop=True)


def mount_training_api(app, generation):
    service = TrainingService(generation)

    @app.get("/api/datasets/{dataset_id}/training-options")
    def options(dataset_id: str, export_id: str):
        return invoke(service.options, dataset_id, export_id)

    @app.post("/api/trainings", status_code=202)
    def submit(body: TrainingRequest, idempotency_key: str = Header(min_length=1, max_length=128)):
        return invoke(service.submit, body, idempotency_key)

    @app.get("/api/trainings")
    def recent(dataset_id: str):
        return invoke(service.recent, dataset_id)

    @app.get("/api/trainings/{task_id}")
    def get(task_id: UUID):
        return invoke(service.get, str(task_id))

    @app.post("/api/trainings/{task_id}/cancel", status_code=202)
    def cancel(task_id: UUID, body: TaskCommand, idempotency_key: str = Header(min_length=1, max_length=128)):
        return invoke(service.cancel, str(task_id), body, idempotency_key)

    @app.get("/api/trainings/{task_id}/files/{name}")
    def download(task_id: UUID, name: str):
        return invoke(service.download, str(task_id), name)
