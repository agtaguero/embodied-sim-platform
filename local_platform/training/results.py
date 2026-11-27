"""Read small reports from ledger-verified outputs without hydrating checkpoints."""
import json

from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA, OUTPUT_SCHEMA, digest
from local_platform.cluster_execution.artifact_store.sealed_files import SealedFiles
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.runner import RemoteHandle


class PublishedTrainingResult:
    def __init__(self, runner, detail, attempt, *, failure=False):
        self.store = runner.executor.store
        self.handle = RemoteHandle(runner, attempt)
        self.detail, self.attempt, self.failure = detail, attempt, failure
        self.assert_current()
        publication = attempt.get("result")
        if (attempt["envelope"]["payload"].get("schema") != OBJECT_SCHEMA
                or not isinstance(publication, dict) or publication.get("cleanup_complete") is not True
                or publication.get("status") != ("failed" if failure else "succeeded")):
            raise ValueError("训练结果缺少已回收的对象发布记录")
        descriptor = publication.get("artifacts", {})
        with self.store.unit_of_work(read_only=True):
            if failure:
                diagnostic = self.store.failure_diagnostic(attempt["attempt_id"])
                if not diagnostic or diagnostic["artifact_ref"] != publication.get("artifact_ref"):
                    raise AttemptFenced("训练诊断未完成验证登记")
                row = self.store.db.execute("SELECT digest,manifest FROM artifact_manifests WHERE digest=%s",
                                            (diagnostic["manifest_sha256"],)).fetchone()
            else:
                row = self.store.db.execute("""SELECT m.digest,m.manifest FROM publications p
                    JOIN artifact_manifests m ON m.digest=p.manifest_digest
                    WHERE p.task_id=%s AND p.attempt_id=%s AND p.result_slot='execution-output'""",
                    (detail["task_id"], attempt["attempt_id"])).fetchone()
        if row is None or row["digest"] != descriptor.get("sha256"):
            raise AttemptFenced("训练产物清单未完成当前尝试的发布验证")
        sealed = row["manifest"]
        identity = {key: attempt[key] for key in ("scope", "run_id", "attempt_id", "fencing_token", "pod_uid")}
        if (not identity["pod_uid"] or sealed.get("schema") != OUTPUT_SCHEMA
                or any(sealed.get(key) != value for key, value in identity.items())
                or digest({key: value for key, value in sealed.items() if key != "sha256"}) != sealed.get("sha256")
                or sealed["sha256"] != descriptor.get("manifest_sha256")):
            raise ValueError("训练产物清单身份与已验证记录不一致")
        self.manifest = runner.executor.artifacts.resolve("default", publication["artifact_ref"],
                                                          candidate=attempt["attempt_id"] if failure else None)
        if self.manifest["sha256"] != publication.get("artifact_manifest_sha256"):
            raise ValueError("训练对象版本清单与已验证发布不一致")
        self.objects = SealedFiles(runner.executor.artifacts.objects, self.manifest["files"])
        expected = [*sealed["files"], {key: descriptor[key] for key in ("path", "sha256", "size_bytes")}]
        actual = [{key: item[key] for key in ("path", "sha256", "size_bytes")} for item in self.manifest["files"]]
        if sorted(expected, key=lambda row: row["path"]) != sorted(actual, key=lambda row: row["path"]):
            raise ValueError("训练对象版本条目与已验证产物不一致")

    def assert_current(self):
        self.handle.assert_current(require_completed=True, allow_terminal_failure=self.failure)
        attempt = self.handle.attempt
        with self.store.unit_of_work(read_only=True) as work:
            task = work.tasks.get(self.detail["task_id"])
        if (task["project_id"] != "default" or task["current_attempt_id"] != self.handle.attempt_id
                or task["desired_state"] != "RUN" or task["status"] != ("FAILED" if self.failure else "SUCCEEDED")
                or task["revision"] != self.detail["revision"] or attempt.get("cancelled_at")
                or attempt["state"] != ("failed" if self.failure else "succeeded")):
            raise AttemptFenced("训练产物已不属于当前未取消的任务尝试")

    def json(self, name, maximum):
        self.assert_current()
        result = json.loads(self.objects.read(name, min(maximum, 1024**2)))
        if not isinstance(result, dict):
            raise ValueError("训练报告必须是 JSON 对象")
        self.assert_current()
        return result

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                self.assert_current()
        finally:
            self.objects.close()
