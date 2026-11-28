"""Read and coalesce target-image display checks across public API replicas."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from math import ceil
from uuid import uuid4

from local_platform.persistence.business_queue import BusinessQueue
from local_platform.execution_errors import AttemptFenced, ReplicaCacheStateError
from local_platform.persistence.postgres import connect
from local_platform.read_cache import ReadCache
from .artifact_store.storage import ObjectVersionMissing
from .models import document_digest
from .runner import RemoteHandle, RemoteWorkerRunner


TERMINAL = {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED"}


def _storage_denial(exc):
    try:
        from botocore.exceptions import (ClientError, CredentialRetrievalError, NoCredentialsError,
                                         ParamValidationError, PartialCredentialsError)
    except ImportError:
        return None
    if isinstance(exc, (CredentialRetrievalError, NoCredentialsError, PartialCredentialsError)):
        return "对象存储读取凭证不可用，恢复后可重新读取"
    if isinstance(exc, ParamValidationError):
        return "对象存储读取参数无效，请核对存储配置"
    if not isinstance(exc, ClientError):
        return None
    response = exc.response
    code = response.get("Error", {}).get("Code")
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if exc.operation_name == "HeadBucket" and status == 404:
        return "对象存储未确认该版本所在的存储桶，请核对存储配置"
    if status != 403:
        return {"404": "对象存储未确认该版本是否可读，请核对存储配置",
                "AuthorizationHeaderMalformed": "对象存储未接受读取签名，请核对区域和端点",
                "InvalidRequest": "对象存储拒绝读取请求，请核对存储配置",
                "NoSuchBucket": "无法找到导出检查的存储桶，请核对存储配置",
                "PermanentRedirect": "对象存储端点已更改，请核对存储配置",
                "InvalidArgument": "对象存储拒绝此次读取请求，请核对存储配置"}.get(code)
    if code in {"AccessDenied", "AllAccessDisabled"}:
        return "对象存储拒绝读取已发布的导出检查，请核对项目读取权限"
    if code == "RequestTimeTooSkewed":
        return "对象存储报告请求时间偏差，请核对服务时钟后重新读取"
    if code in {"ExpiredToken", "RequestExpired", "TokenRefreshRequired"}:
        return "对象存储报告读取凭证或请求已过期，请在恢复后重新读取"
    if code == "InvalidObjectState":
        return "对象当前不可读，请核对归档或恢复状态后重新读取"
    return "对象存储拒绝读取该版本的导出检查"


class DisplayProbes:
    """Display checks have their own task receipts and never authorize execution."""

    def __init__(self, cluster):
        self.runner = RemoteWorkerRunner(cluster)
        self.store = cluster.executor.store
        self.results = ReadCache(max_entries=16)

    def _latest(self, scope, prefix):
        with self.store.unit_of_work(read_only=True):
            return self.store.db.execute(
                """SELECT id,status,source_id,current_attempt_id,stop_reason,created_at,updated_at,
                   coalesce(finalize_deadline_at,run_deadline_at,startup_deadline_at,queue_deadline_at) AS deadline,
                   EXISTS(SELECT 1 FROM publications p WHERE p.task_id=t.id
                     AND p.attempt_id=t.current_attempt_id AND p.result_slot='execution-output') AS published
                   FROM tasks t WHERE project_id='default' AND scope=%s AND source_id LIKE %s
                   ORDER BY created_at DESC,id DESC LIMIT 1""", (scope, prefix + "%")
            ).fetchone()

    def _admit(self, scope, prefix, seen_id, handler, invocation, profile, repair_marker=""):
        # Only duplicate requests for this display fingerprint share a lock. No
        # authority, task or queue row is held while the empty input is sealed.
        with connect(self.store.database.credential) as election, election.transaction():
            election.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (prefix,))
            current = self._latest(scope, prefix)
            if current and (current["id"] != seen_id or current["status"] not in TERMINAL):
                return current
            # Other replicas can recognize an automatic replacement after it finishes.
            source = prefix + repair_marker + uuid4().hex
            with BusinessQueue(self.store).reserve("task:" + scope, source,
                        queue_wait_seconds=profile.budget("queue_wait_seconds", None)):
                self.runner.accept_object_task(scope, source, handler, invocation, profile, {})
            return self._latest(scope, prefix)

    def observe(self, scope, handler, invocation, *, route, fingerprint=None, start=False, refresh=False, max_age=None):
        if handler not in {"runtime.probe", "capture.catalog", "generation.catalog", "dataset.export_capabilities"}:
            raise ValueError("This handler is not a read-only display check")
        profile = self.runner.executor.resolve_profile(route, handler)
        fixed_handlers = {"capture.catalog", "generation.catalog", "dataset.export_capabilities"}
        fixed = self.runner.configuration.immutable_input_identity(profile) if handler in fixed_handlers else None
        identity = [scope, route, handler, invocation, profile.sha256, fingerprint]
        if fixed is not None:
            identity.append(fixed)
        prefix = "display-" + document_digest(identity) + "-"
        task = self._latest(scope, prefix)
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(task["updated_at"])).total_seconds() if task else 0
        fixed_publication = fixed is not None and task and task["status"] == "SUCCEEDED" and task["published"]
        export = handler == "dataset.export_capabilities"
        repair_task = task and task.get("source_id", "").startswith(prefix + "repair-")
        result = error = failure = None
        expired = max_age is not None and age > max_age
        if (export and task and task["status"] == "SUCCEEDED" and task["published"]
                and (fixed_publication or not expired) and not (start and refresh)):
            result, error, failure = self._read_export(task, profile, invocation)
            if fixed_publication and expired and result is not None:
                reader = result["lerobot_v3"]
                fixed_publication = reader["available"] is True or (
                    reader["available"] is False and reader.get("probe_outcome") in {
                        "interpreter_missing", "interpreter_symlink_loop", "reader_incompatible",
                    }
                )
            if error:
                fixed_publication = False
        stale = expired and not fixed_publication
        retired_repair = repair_task and task["source_id"].startswith(prefix + "repair-retired-")
        immediate_repair = (failure == "retired" and not retired_repair) or (failure == "invalid" and not repair_task)
        if (start and failure != "unavailable" and
                (task is None or task["status"] in TERMINAL and (refresh or stale or immediate_repair))):
            # An aged repair keeps the cooldown even when its old result was skipped.
            repair_marker = ""
            if not refresh and (error is not None or repair_task):
                repair_marker = "repair-retired-" if failure == "retired" or retired_repair else "repair-"
            task = self._admit(scope, prefix, task["id"] if task else None, handler, invocation, profile,
                               repair_marker)
            result, error, stale = None, None, False
        if not task:
            return {}, None
        phase = task["status"]
        if phase in {"FAILED", "EXPIRED", "CANCELLED"} or (
            phase == "RECOVERY_REQUIRED" and task["stop_reason"] not in {"STOP_AFTER_COMPLETE", "FINALIZE_DEADLINE"}
        ):
            error = task["stop_reason"] or phase
        if phase == "SUCCEEDED" and not task["published"]:
            error = "已结束的检查缺少已发布结果"
        if export and phase == "SUCCEEDED" and not error and result is None:
            result, error, _ = self._read_export(task, profile, invocation)
        info = {"task_id": task["id"], "attempt_id": task["current_attempt_id"], "phase": phase,
                "refreshing": phase not in TERMINAL and not error, "error": error, "deadline_at": task["deadline"],
                "checked_at": task["updated_at"] if phase == "SUCCEEDED" and not error else None}
        if error and repair_task and failure in {"invalid", "retired"} and max_age is not None:
            info["retry_after_seconds"] = max(1, ceil(max_age - age))
        if phase != "SUCCEEDED" or error:
            return info, None
        info["stale"] = bool(stale)
        return info, result if result is not None else self._result(task, profile, invocation)

    def _read_export(self, task, profile, invocation):
        """Only a definitively unusable completion is eligible for automatic replacement."""
        try:
            result = self._result(task, profile, invocation)
            reader = result.get("lerobot_v3")
            if not isinstance(reader, dict) or type(reader.get("available")) is not bool:
                raise ValueError("Published export check lacks the reader result")
            return result, None, None
        except ReplicaCacheStateError:
            return None, "当前副本无法安全读取已发布的导出检查", "unavailable"
        except (AttemptFenced, ObjectVersionMissing):
            return None, "导出检查的尝试或已封存结果已失效", "retired"
        except (FileNotFoundError, KeyError, ValueError):
            return None, "导出检查的尝试或已封存结果已失效", "invalid"
        except OSError:
            return None, "已发布的导出检查暂时无法读取，存储恢复后可重新读取", "unavailable"
        except Exception as exc:
            reason = _storage_denial(exc)
            if reason is None:
                raise
            return None, reason, "unavailable"

    def _result(self, task, profile, invocation):
        attempt = self.store.get(task["current_attempt_id"])
        handle = RemoteHandle(self.runner, attempt)
        handle.assert_current(require_completed=True)
        if attempt["envelope"]["profile_sha256"] != profile.sha256 or attempt["envelope"]["payload"]["invocation"] != invocation:
            raise ValueError("Published display check differs from its requested image or invocation")

        def load():
            with self.runner.verify(handle, attempt) as verified:
                return verified.result

        return deepcopy(self.results.get((task["id"], attempt["attempt_id"], attempt["result_sha256"]), load))
