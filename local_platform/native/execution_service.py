"""Durable native configuration attempts on the platform's existing run queue."""
from collections import OrderedDict
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
import uuid

from fastapi import HTTPException
from local_platform.execution_errors import AttemptFenced, VersionReadUnavailable

from local_platform.persistence.domain import local_schema
from local_platform.evaluation_protocols import digest
from local_platform.native import listing
from local_platform.native.serde import atomic_json, now
from local_platform.read_cache import ReadCache, file_stamp
from local_platform.native.processes import _read_registry, process_identity, reap_owned_processes

ROOT = Path(__file__).resolve().parents[2]
TERMINAL = {"succeeded", "failed", "cancelled"}
DISCLOSURE = {"official_score_available": False, "reference_pipeline_conformance": "NOT_VERIFIED"}
PHASE_EVENTS = {"checking_inputs": "启动前核验本次评测的文件和权重", "loading_policy": "加载评测策略", "initializing_native": "初始化原生环境",
                "evaluating": "开始原生评测", "cleaning_up": "正在回收执行资源", "finished": "原生执行已结束"}
LOG_TAIL_BYTES = 64 * 1024
LOCAL_ACTIVITY = ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup")


def local_active_runs(manager):
    return set().union(*(getattr(manager, name, ()) for name in LOCAL_ACTIVITY))


def remote_active_runs(manager):
    """Native run IDs whose remote attempt has not completed verified reclamation."""
    cluster = getattr(manager, "cluster_execution", None)
    return cluster.executor.store.unreclaimed_run_ids("native") if cluster is not None else set()


def remote_active_streams(db, namespace, run_ids):
    if not run_ids:
        return set()
    return {row[0] for row in db.execute(f"SELECT DISTINCT stream_id FROM {namespace}_stream_runs "
        "WHERE run_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(run_ids)),))}


def stream_busy(run_id, stream_id, local_runs, remote_streams):
    """Work a stream still owns beyond its recorded status.

    Detail, list, retry and comparison share this rule. Local processes follow
    the latest attempt; any unreclaimed remote attempt of the stream, including
    one superseded by a later retry, keeps the whole stream busy.
    """
    return run_id in local_runs or stream_id in remote_streams


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class NativeExecutionService:
    """Shared queue ledger; subclasses supply native contracts and execution only.

    namespace/source are fixed class constants, never request-controlled SQL.
    Native metrics and camera layouts remain owned by each benchmark subclass.
    """
    image_policy_catalog = False
    disclosure = DISCLOSURE

    def __init__(self, manager, plans, *, project=ROOT):
        self.manager, self.store, self.plans = manager, manager.store, plans
        self.project = Path(project).resolve()
        self._video_checks = ReadCache(max_entries=128)
        self._local_previews = OrderedDict()
        self.lock = threading.RLock()
        with self.store.lock, self.store.db:
            local_schema(self.store.db, f"""
                CREATE TABLE IF NOT EXISTS {self.namespace}_executions (
                    id TEXT PRIMARY KEY,created_at TEXT NOT NULL,document TEXT NOT NULL,sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS {self.namespace}_execution_keys (
                    key TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,execution_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS {self.namespace}_stream_runs (
                    run_id TEXT PRIMARY KEY,execution_id TEXT NOT NULL,stream_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,status TEXT NOT NULL,error TEXT,run_deleted INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS {self.namespace}_attempt_history ON {self.namespace}_stream_runs(stream_id,created_at);
                CREATE TABLE IF NOT EXISTS {self.namespace}_attempt_state (
                    run_id TEXT PRIMARY KEY,phase TEXT NOT NULL,result TEXT,sha256 TEXT);
                CREATE TRIGGER IF NOT EXISTS {self.namespace}_run_update AFTER UPDATE ON runs
                WHEN json_extract(NEW.payload,'$.source_kind')='{self.source}'
                BEGIN UPDATE {self.namespace}_stream_runs SET status=NEW.status,
                    error=json_extract(NEW.payload,'$.error') WHERE run_id=NEW.id; END;
                CREATE TRIGGER IF NOT EXISTS {self.namespace}_run_delete AFTER DELETE ON runs
                WHEN json_extract(OLD.payload,'$.source_kind')='{self.source}'
                BEGIN UPDATE {self.namespace}_stream_runs SET run_deleted=1 WHERE run_id=OLD.id; END;
                {listing.tables(self.namespace)}
            """)

    def options(self, *, offset=0, limit=50):
        page = self.plans.list(offset=offset, limit=limit, archived=False, protocol_ids=self.protocol_ids)
        cluster = getattr(self.manager, "cluster_execution", None)
        models = cluster.native_models(self) if self.image_policy_catalog and cluster is not None else self.option_models()
        return {"protocol_ids": sorted(self.protocol_ids), "execution_profile": self.profile,
                "plans": {**page, "items": [{"id": row["id"], "name": row["name"],
                    "protocol_id": row["plan"]["protocol"]["id"], "archived": row["archived"]} for row in page["items"]]},
                "models": {"items": models},
                "retry_rule": self.retry_rule,
                "capacity": self.manager.compute_lock.snapshot(), **DISCLOSURE}

    def prepare_inputs(self, plan, streams, request):
        return self.freeze(plan, streams, request)

    def _preview_id(self, built):
        # A receipt can be reconstructed after eviction or a service restart.
        identity = [self.namespace, built["request"], built["plan"]["sha256"],
                    built["contract"], built["preflight"]["sha256"]]
        return str(uuid.uuid5(uuid.NAMESPACE_URL, digest(identity)))

    def _build(self, payload, **options):
        request = self.Create.model_validate(payload).model_dump()
        cluster = getattr(self.manager, "cluster_execution", None)
        check_id = options.get("check_id")
        if check_id and cluster is None:
            with self.lock:
                previous = self._local_previews.get(check_id)
            if previous is not None:
                header = self.plans.header(request["plan_id"])
                if (previous["request"] != request or previous["plan"]["sha256"] != header["plan"]["sha256"]
                        or header["archived"] or header.get("deleted") or any(header["binding"][k] != "current" for k in ("catalog_status", "planner_status"))):
                    raise HTTPException(409, "安装或方案选择已改变，请重新核验")
                return previous
        record = self.plans.get(request["plan_id"], full=True)
        if record["archived"] or record.get("deleted") or any(record["binding"][key] != "current" for key in ("catalog_status", "planner_status")):
            raise HTTPException(409, "需要未归档且身份有效的新计划")
        try:
            contract = self.contract(record["plan"])
            cloud = None
            if cluster is not None:
                prepared = cluster.prepare_native(self, record, contract, request, **options)
                if isinstance(prepared, dict):
                    if prepared.get("status") == "SUCCEEDED":
                        prepared["preview"] = self._preview(record["plan"], contract, request["plan_id"])
                    return prepared
                preflight, cloud = prepared
            else:
                preflight = self.prepare_inputs(record["plan"], contract["streams"], request)
        except VersionReadUnavailable:
            raise
        except (AttemptFenced, OSError, ValueError) as exc:
            raise HTTPException(409, f"{self.label} 原生预检未通过：" + str(exc)) from exc
        built = {"request": request, "plan": record["plan"], "plan_name": record["name"],
                 "contract": contract, "preflight": preflight, **({"cluster": cloud} if cloud is not None else {})}
        if cluster is None and check_id and self._preview_id(built) != check_id:
            raise HTTPException(409, "安装或方案已改变，请重新核验")
        return built

    @staticmethod
    def _preview(plan, contract, plan_id):
        return {"plan_id": plan_id, "classification": plan["classification"],
                "streams": contract["streams"], "requested_cases": plan["requested_cases"],
                "ready": True, "readiness_scope": "inputs_verified_native_validation_pending",
                "retry_rule": contract["retry_rule"], **DISCLOSURE}

    def preview(self, payload, **options):
        built = self._build(payload, **options)
        if built.get("kind") == "native_preflight_check":
            return built
        preview = self._preview(built["plan"], built["contract"], payload["plan_id"])
        if getattr(self.manager, "cluster_execution", None) is None:
            identifier = self._preview_id(built)
            with self.lock:
                self._local_previews[identifier] = built
                self._local_previews.move_to_end(identifier)
                if len(self._local_previews) > 4:
                    self._local_previews.popitem(last=False)
            preview.update(preparation_id=identifier, readiness_scope="installation_and_plan_checked")
        return preview

    def check_request(self, identifier):
        checks = getattr(getattr(self.manager, "cluster_execution", None), "native_checks", None)
        if checks is None:
            raise HTTPException(404, "原生校验不存在")
        try:
            return checks.request(checks.row(identifier, self), self)
        except (KeyError, TypeError, ValueError, AttemptFenced) as exc:
            raise HTTPException(409, "校验的封存请求不可核验") from exc
        except OSError as exc:
            raise HTTPException(503, "校验的封存请求暂时无法读取，可重读同一编号",
                                headers={"Retry-After": "2"}) from exc

    def create(self, payload, key=None, *, _prepared=None, check_id=None):
        request = self.Create.model_validate(payload).model_dump()
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 240):
            raise HTTPException(422, "幂等键长度应为1–240")
        # No engine/asset scan under either the service or lifecycle mutex.
        with self.lock:
            existing = self._idempotent(key, request)
            if existing:
                return self.get(existing)
        built = _prepared if _prepared is not None else self._build(request, **({"check_id": check_id} if check_id else {}))
        with self.lock:
            existing = self._idempotent(key, request)
            if existing:
                return self.get(existing)
            if built["request"] != request:
                raise HTTPException(409, "预检请求与创建请求不同")
            identifier = self.id_prefix + uuid.uuid4().hex
            value = {"id": identifier, "created_at": now(), "name": request["name"] or built["plan_name"],
                     "plan_id": request["plan_id"], "plan_name": built["plan_name"], **self.identity(built["plan"], built["preflight"]),
                     "plan": built["plan"], "contract": built["contract"], "preflight": built["preflight"],
                     "classification": built["plan"]["classification"],
                     "requested_cases": built["plan"]["requested_cases"],
                     "streams": [{**row, "stream_id": self.id_prefix + digest([identifier, row["configuration_id"], row["eval_seed"]])}
                                 for row in built["contract"]["streams"]]}
            if "cluster" in built:
                value["cluster"] = built["cluster"]
            with self.store.lock, self.store.db:
                self.store.db.execute(f"INSERT INTO {self.namespace}_executions VALUES(?,?,?,?)",
                                      (identifier, value["created_at"], encode(value), digest(value)))
                self.store.db.execute(f"INSERT INTO {self.namespace}_list_definitions VALUES(?,?,?)",
                                      (identifier, value["plan_id"], encode(listing.definition(self, value))))
                if key:
                    self.store.db.execute(f"INSERT INTO {self.namespace}_execution_keys VALUES(?,?,?)", (key, digest(request), identifier))
            return self.get(identifier)

    def _idempotent(self, key, request):
        with self.store.lock:
            row = self.store.db.execute(f"SELECT * FROM {self.namespace}_execution_keys WHERE key=?", (key,)).fetchone() if key else None
        if row and row["request_sha256"] != digest(request):
            raise HTTPException(409, "幂等键已用于不同请求")
        return row["execution_id"] if row else None

    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute(f"SELECT document,sha256 FROM {self.namespace}_executions WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, f"{self.label} 执行不存在")
        return self.decode_definition(identifier, row["document"], row["sha256"])

    @staticmethod
    def decode_definition(identifier, document, sha256):
        value = json.loads(document)
        if digest(value) != sha256 or value["id"] != identifier:
            raise HTTPException(409, "冻结执行定义已改变")
        return value

    @staticmethod
    def _stream(value, stream_id):
        stream = next((row for row in value["streams"] if row["stream_id"] == stream_id), None)
        if stream is None:
            raise HTTPException(404, "原生配置流不存在")
        return stream

    def _latest(self, stream_id):
        with self.store.lock:
            row = self.store.db.execute(f"SELECT * FROM {self.namespace}_stream_runs WHERE stream_id=? ORDER BY created_at DESC,run_id DESC LIMIT 1",
                                        (stream_id,)).fetchone()
        return dict(row) if row else None

    def _remote_active_runs(self):
        return remote_active_runs(self.manager)

    def _remote_active_streams(self):
        runs = self._remote_active_runs()
        if not runs:
            return set()
        with self.store.lock:
            return remote_active_streams(self.store.db, self.namespace, runs)

    def _active(self, row, remote_streams=None):
        if row is None:
            return False
        if row["status"] not in TERMINAL:
            return True
        return stream_busy(row["run_id"], row["stream_id"], local_active_runs(self.manager),
                           self._remote_active_streams() if remote_streams is None else remote_streams)

    def get(self, identifier):
        return self.aggregate(self._detail(identifier))

    def aggregate(self, detail):
        return detail

    def _detail(self, identifier):
        value = self._load(identifier)
        with self.store.lock:
            rows = listing.latest_attempts(self.store.db, self.namespace, [identifier], compact=False)
        attempts = {row["stream_id"]: row for row in rows}
        streams = []
        remote_streams = self._remote_active_streams()
        for stream in value["streams"]:
            latest = attempts.get(stream["stream_id"])
            active = self._active(latest, remote_streams)
            status = "cleaning_up" if active and latest["status"] in TERMINAL else latest["status"] if latest else "ready"
            result = self._result(latest, value, stream, latest["run_id"]) if latest else None
            complete = bool(latest and latest["status"] == "succeeded" and not latest["run_deleted"] and not active
                            and result and result["status"] == "completed")
            result = result or {}
            streams.append({**stream, "status": status,
                            "run_id": latest["run_id"] if latest else None, "results_complete": complete,
                            "state": {}, "phase": (latest["phase"] if latest else None) or "not_started",
                            **self.progress(result),
                            "can_execute": latest is None, "can_resume": latest is not None and not active and not complete,
                            "can_cancel": active and latest["status"] not in TERMINAL,
                            "error": latest["error"] if latest else None})
        active_count = sum(row["can_cancel"] or row["status"] == "cleaning_up" for row in streams)
        self.mark_unsupported(value, streams)
        wall_limit = self._wall_limit(value)
        return {**listing.header(self, value), "streams": streams,
                **({"max_wall_seconds": wall_limit} if wall_limit is not None else {}),
                "results_complete": all(row["results_complete"] for row in streams),
                "active_streams": active_count, **DISCLOSURE}

    def mark_unsupported(self, value, streams):
        pass

    def list_summaries(self, kind, *, plan_id, offset, limit):
        self.plans._page(offset, limit, 100)
        return listing.page(self, kind, plan_id=plan_id, offset=offset, limit=limit)

    def list(self, *, offset=0, limit=50):
        self.plans._page(offset, limit, 100)
        with self.store.lock:
            total = self.store.db.execute(f"SELECT COUNT(*) FROM {self.namespace}_executions").fetchone()[0]
            rows = self.store.db.execute(f"SELECT id FROM {self.namespace}_executions ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                                        (limit, offset)).fetchall()
        return {"items": [self.get(row[0]) for row in rows], "total": total, "offset": offset, "limit": limit}

    def _verify(self, value, *, at_launch=False):
        cluster = getattr(self.manager, "cluster_execution", None)
        if not at_launch and cluster is None:
            if value.get("cluster"):
                raise HTTPException(409, "云端执行定义只能在其冻结资源池中运行")
            header = self.plans.header(value["plan_id"])
            if ((header["archived"] and not header.get("deleted")) or header["plan"]["sha256"] != value["plan"]["sha256"]
                    or any(header["binding"][key] != "current" for key in ("catalog_status", "planner_status"))):
                raise HTTPException(409, "来源方案已归档或身份已变化")
            return value["preflight"]
        record = self.plans.get(value["plan_id"], full=True)
        if ((record["archived"] and not record.get("deleted")) or record["plan"] != value["plan"]
                or any(record["binding"][key] != "current" for key in ("catalog_status", "planner_status"))):
            raise HTTPException(409, "来源方案已归档或身份已变化")
        if self.contract(record["plan"]) != value["contract"]:
            raise HTTPException(409, "原生执行契约已改变")
        if cluster is not None:
            binding = value.get("cluster")
            if not binding:
                raise HTTPException(409, "需要在当前云端镜像中新建原生预检；旧本机资格不能迁移")
            profile = cluster.native_profile(self, binding["preflight_request"])
            if (not binding or binding.get("profile_sha256") != profile.sha256
                    or binding.get("image_digest") != profile.image):
                raise HTTPException(409, "需要在当前云端镜像中新建原生预检；旧本机资格不能迁移")
            proof = cluster.executor.store.get(binding["preflight_attempt_id"])
            if (proof["state"] != "succeeded" or not proof["cleanup_complete"]
                    or proof["result_sha256"] != binding["preflight_result_sha256"]):
                raise HTTPException(409, "云端原生预检证据不可用")
            return value["preflight"]
        if value.get("cluster"):
            raise HTTPException(409, "云端执行定义只能在其冻结资源池中运行")
        current = self.freeze(value["plan"], value["streams"], value["preflight"])
        if current != value["preflight"]:
            raise HTTPException(409, "原生源码、模型、资产或运行环境已改变，请创建新执行")
        return current

    def _wall_limit(self, value):
        binding = value.get("cluster")
        if not binding:
            return None
        cluster = getattr(self.manager, "cluster_execution", None)
        configuration = getattr(getattr(cluster, "executor", None), "configuration", None)
        for profile in getattr(configuration, "profiles", {}).values():
            if profile.sha256 == binding.get("profile_sha256") and profile.image == binding.get("image_digest"):
                return profile.wall_seconds
        return None

    def run_budget(self, value, request):
        budget = self.Budget.model_validate(request).model_dump()
        ceiling = self._wall_limit(value)
        if ceiling is not None and budget["wall_seconds"] > ceiling:
            if "wall_seconds" in request:
                raise HTTPException(422, f"目标执行配置的墙钟上限为 {ceiling} 秒")
            budget["wall_seconds"] = ceiling
        return budget

    def option_models(self):
        models = self.models()
        cluster = getattr(self.manager, "cluster_execution", None)
        config = getattr(getattr(cluster, "executor", None), "configuration", None)
        settings = getattr(config, "evaluation_warmup_seconds", {})
        serial = self.source in {"robotwin_serial_native", "robocasa_serial_native"}
        if not settings or (not serial and self.source != "libero_native"):
            return models
        registered = {m["id"]: m for m in self.manager.models.list() if m.get("status") == "READY"}
        if serial:
            # Each qualified profile remains selectable during a candidate rollout.
            seen = {m.get("cluster_profile_id") for m in models if m.get("status") == "READY"}
            known = {m.get("id") for m in models}
            for model in registered.values():
                profile = model.get("cluster_profile_id")
                if (profile in config.profiles and profile not in seen and model["id"] not in known
                        and self.registry.owns(model)):
                    item = self.registry.model(model["id"])
                    if item["status"] == "READY":
                        models.append(item)
                        seen.add(profile)
        options = []
        for item in models:
            model = registered.get(item.get("id"), {})
            profile = config.profiles.get(model.get("cluster_profile_id"))
            if (profile and profile.id in settings and item["status"] == "READY"
                    and model.get("cluster_profile_sha256") == profile.sha256
                    and model.get("cluster_image_digest") == profile.image):
                item = {**item, "warmup_idle_seconds": settings[profile.id]}
            options.append(item)
        return options

    def warmup_capability(self, model_id):
        cluster = getattr(self.manager, "cluster_execution", None)
        if cluster and hasattr(cluster, "native_warmup_capability"):
            return cluster.native_warmup_capability(self, model_id)
        return {"supported": False}

    def warmup_status(self, identifier, stream_id, run_id, *, submit=False, browser_timing=None):
        value, row = self._attempt_record(identifier, stream_id, run_id)
        if row["run_deleted"]:
            raise HTTPException(410, "预热记录已删除")
        run = self.store.get(run_id, private=True)
        warmup = run.get("_evaluation_warmup")
        if not warmup or (submit and self._latest(stream_id)["run_id"] != run_id):
            raise HTTPException(409, "此配置没有对应的预热任务")
        status = self.manager.cluster_execution.native_warmup_status(
            run_id, warmup["idle_seconds"], submit=submit, browser_timing=browser_timing)
        if status["stage"] == "queued" and row["status"] in TERMINAL:
            status["stage"] = row["status"]
        return status

    def enqueue(self, identifier, stream_id, budget, *, resume=False, _preflight=None, prepare=False):
        value = self._load(identifier)
        budget = self.run_budget(value, budget)
        stream = self._stream(value, stream_id)
        if _preflight is None:
            self._verify(value)
        else:
            _preflight.check(value)
        warmup = None
        if prepare:
            capability = self.warmup_capability(value.get("model_id"))
            if not capability["supported"]:
                raise HTTPException(409, "当前模型没有获准使用预热资源")
            warmup = {"idle_seconds": capability["idle_seconds"]}
        election = self.manager.cluster_execution.native_warmup_lock(stream_id) if prepare else nullcontext()
        with self.lock, self.manager.proc_lock, election:
            latest = self._latest(stream_id)
            if prepare and latest and latest["status"] not in TERMINAL and not latest["run_deleted"]:
                if self.store.get(latest["run_id"], private=True).get("_evaluation_warmup") == warmup:
                    return self.get(identifier)
            if self._active(latest):
                raise HTTPException(409, "前一尝试尚在运行或清理")
            if latest:
                if not (resume or prepare):
                    raise HTTPException(409, "已有尝试，需显式重试该配置")
                if not latest["run_deleted"]:
                    self.assert_stopped(latest["run_id"])
                if latest["status"] == "succeeded" and not latest["run_deleted"]:
                    current = self.get(identifier)
                    if self._stream(current, stream_id)["results_complete"]:
                        return current
            if warmup:
                return self._queue_streams(value, [stream], budget, warmup=warmup)
            return self._queue_streams(value, [stream], budget)

    def enqueue_pending(self, identifier, budget, *, _preflight=None):
        """Atomically enqueue untouched configurations; never retry an attempt."""
        value = self._load(identifier)
        budget = self.run_budget(value, budget)
        if _preflight is None:
            self._verify(value)
        else:
            _preflight.check(value)
        with self.lock, self.manager.proc_lock:
            streams = [stream for stream in value["streams"] if self._latest(stream["stream_id"]) is None]
            return self._queue_streams(value, streams, budget)

    def _queue_streams(self, value, streams, budget, *, warmup=None):
        # Both callers hold service/proc locks. Persist the entire selection and
        # its logs before publishing queue entries, so a failed transaction adds none.
        runs = []
        definition_sha256 = digest(value)
        for stream in streams:
            run_id = uuid.uuid4().hex[:16]
            runs.append({"id": run_id, "status": "queued", "created_at": now(), "source_kind": self.source,
                f"{self.namespace}_execution_id": value["id"], f"{self.namespace}_stream_id": stream["stream_id"],
                **({"_evaluation_warmup": warmup} if warmup else {}),
                **self.run_fields(stream, value), "purpose": "model_evaluation", "policy_id": "registered",
                "episodes": stream["requested_cases"], "seed": stream["eval_seed"], "max_steps": stream["max_steps"],
                "max_wall_seconds": budget["wall_seconds"], "capture_mode": "video", f"_{self.namespace}_budget": budget,
                "execution_binding": {f"{self.namespace}_definition_sha256": definition_sha256}})
        with self.store.lock, self.store.db:
            for run in runs:
                self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)",
                    (run["id"], "queued", run["created_at"], encode(run)))
                self.store.db.execute(f"INSERT INTO {self.namespace}_stream_runs(run_id,execution_id,stream_id,created_at,status) VALUES(?,?,?,?,?)",
                    (run["id"], value["id"], run[f"{self.namespace}_stream_id"], run["created_at"], "queued"))
                self.store.db.execute(f"INSERT INTO {self.namespace}_attempt_state(run_id,phase) VALUES(?,?)", (run["id"], "queued"))
                # Store.log opens its own transaction context and would commit
                # this batch early; insert directly into the current transaction.
                self.store.db.execute("INSERT INTO logs(run_id,time,level,message) VALUES(?,?,?,?)",
                    (run["id"], now(), "info", f"{self.label} 原生配置入队；重试从首例重新运行，不续接旧策略随机流。"[:16000]))
        for run in runs:
            self.manager.queue.put(run["id"])
        return self.get(value["id"])

    def cancel(self, identifier, stream_id=None, *, run_id=None):
        if run_id is not None:
            _, attempt = self._attempt_record(identifier, stream_id, run_id)
            if not attempt["run_deleted"] and attempt["status"] not in TERMINAL:
                self.manager.cancel(run_id)
            return self.get(identifier)
        value = self._load(identifier)
        streams = [self._stream(value, stream_id)] if stream_id is not None else value["streams"]
        for stream in streams:
            latest = self._latest(stream["stream_id"])
            if latest and latest["status"] not in TERMINAL:
                self.manager.cancel(latest["run_id"])
        return self.get(identifier)

    def _run(self, run_id):
        run = self.store.get(run_id, private=True)
        value = self._load(run[f"{self.namespace}_execution_id"])
        stream = self._stream(value, run[f"{self.namespace}_stream_id"])
        if run["execution_binding"][f"{self.namespace}_definition_sha256"] != digest(value):
            raise HTTPException(409, "队列运行与冻结定义不符")
        return run, value, stream

    def prepare_run(self, run_id):
        _, value, _ = self._run(run_id)
        if getattr(self.manager, "cluster_execution", None) is None:
            self._phase(run_id, "checking_inputs")
        self._verify(value, at_launch=True)

    def assert_stopped(self, run_id):
        if run_id in self._remote_active_runs():
            raise HTTPException(409, "前一云端尝试尚未确认回收")
        run, value, stream = self._run(run_id)
        path = self.manager.directory / "runs" / run_id / "native/processes.json"
        if not path.exists():
            return
        registry = _read_registry(path)
        expected = {"run_id": run_id, "execution_id": value["id"], "stream_id": stream["stream_id"]}
        if registry.get("context") != expected:
            raise RuntimeError("Native process ownership differs from the queued run")
        owner = registry["worker_identity"]
        if owner["pid"] != os.getpid():
            try:
                current = process_identity(owner["pid"])
            except FileNotFoundError:
                current = None
            if current == owner:
                raise RuntimeError("Previous native supervisor is still alive")
        reap_owned_processes(path)

    def execute_environment(self, run_id):
        run, value, stream = self._run(run_id)
        if run["status"] != "queued":
            return
        output = self.manager.directory / "runs" / run_id / "native"
        with self.manager.proc_lock:
            if self.store.get(run_id)["status"] != "queued" or self.manager.stop.is_set():
                return
            self.store.update(run_id, status="running", started_at=now())
            self._phase(run_id, self.starting_phase)
        cancelled = lambda: self.manager.stop.is_set() or self.store.get(run_id)["status"] == "cancelled"
        remote = None
        if getattr(self.manager, "cluster_execution", None) is not None:
            result, remote = self._execute_cluster(run, value, stream, output, cancelled)
        else:
            result = self.execute_native(run, value, stream, output, cancelled=cancelled,
                        phase=lambda phase: self._phase(run_id, phase),
                        lease_fds=self.manager.execution_fds(run_id),
                        runtime_environment=self.manager.execution_environment(run_id),
                        ownership={"run_id": run_id, "execution_id": value["id"], "stream_id": stream["stream_id"]})
        with remote if remote is not None else nullcontext():
            count = len(result["cases"])
            if count > stream["requested_cases"] or (result["status"] == "completed" and count != stream["requested_cases"]):
                raise ValueError("Native completion differs from the frozen case count")
            for case, case_id in zip(result["cases"], stream["case_ids"]):
                case["case_id"] = case_id
            result = {**result, "run_id": run_id, "execution_id": value["id"], "stream_id": stream["stream_id"],
                             "plan_sha256": value["plan"]["sha256"], "preflight_sha256": value["preflight"]["sha256"]}
            result["sha256"] = digest(result)
            atomic_json(output / "platform-result.json", result)
            if remote is not None:
                remote.assert_current()
            else:
                self.manager.execution_fds(run_id)
            with self.store.lock, self.store.db:
                self.store.db.execute(f"UPDATE {self.namespace}_attempt_state SET result=?,sha256=?,phase='finished' WHERE run_id=?",
                                      (encode(result), result["sha256"], run_id))
                self.store.db.execute(f"INSERT INTO {self.namespace}_list_results VALUES(?,?)",
                                      (run_id, encode(listing.progress(self, result))))
            with self.manager.proc_lock:
                if self.store.get(run_id)["status"] == "cancelled":
                    return
                status = "succeeded" if result["status"] == "completed" else "failed"
                self.store.log(run_id, f"{self.label} 已发布 {count}/{stream['requested_cases']} 个回合，状态 {status}。",
                               "info" if status == "succeeded" else "error")
                self.store.update(run_id, status=status, phase="finished", finished_at=now(), result=result,
                                  error=None if status == "succeeded" else result["stop_reason"] or result["status"])
            if remote is not None:
                remote.handle.cleanup_inputs()

    def _execute_cluster(self, run, value, stream, output, cancelled):
        return self.manager.cluster_execution.execute_native(self, run, value, stream, output, cancelled)

    def _phase(self, run_id, phase):
        # Cancelled runs are terminal in Store; cleanup evidence still advances
        # in the attempt ledger without rewriting that cancellation barrier.
        with self.store.lock, self.store.db:
            updated = self.store.db.execute(f"UPDATE {self.namespace}_attempt_state SET phase=? WHERE run_id=? AND phase<>?",
                                            (phase, run_id, phase))
            if updated.rowcount:
                self.store.db.execute("INSERT INTO logs(run_id,time,level,message) VALUES(?,?,?,?)",
                                      (run_id, now(), "info", PHASE_EVENTS.get(phase, phase)))
        self.store.update(run_id, phase=phase)

    def attempts(self, identifier, stream_id, *, offset=0, limit=25):
        self._stream(self._load(identifier), stream_id)
        self.plans._page(offset, limit, 100)
        with self.store.lock:
            total = self.store.db.execute(f"SELECT COUNT(*) FROM {self.namespace}_stream_runs WHERE stream_id=?", (stream_id,)).fetchone()[0]
            rows = self.store.db.execute(f"SELECT * FROM {self.namespace}_stream_runs WHERE stream_id=? ORDER BY created_at DESC,run_id DESC LIMIT ? OFFSET ?",
                                        (stream_id, limit, offset)).fetchall()
        return {"items": [dict(row) for row in rows], "total": total, "offset": offset, "limit": limit}

    def _attempt_record(self, identifier, stream_id, run_id):
        value = self._load(identifier)
        self._stream(value, stream_id)
        with self.store.lock:
            row = self.store.db.execute(f"SELECT * FROM {self.namespace}_stream_runs WHERE execution_id=? AND stream_id=? AND run_id=?",
                                        (identifier, stream_id, run_id)).fetchone()
        if row is None:
            raise HTTPException(404, "原生尝试不存在")
        return value, row

    def attempt(self, identifier, stream_id, run_id):
        value, row = self._attempt_record(identifier, stream_id, run_id)
        if row["run_deleted"]:
            return {**dict(row), "evidence_state": "deleted", "result": None}
        with self.store.lock:
            state = self.store.db.execute(f"SELECT * FROM {self.namespace}_attempt_state WHERE run_id=?", (run_id,)).fetchone()
        result = self._result(state, value, self._stream(value, stream_id), run_id)
        cluster = getattr(self.manager, "cluster_execution", None)
        config = getattr(getattr(cluster, "executor", None), "configuration", None)
        detail = {**dict(row), "phase": state["phase"], "result": result, **DISCLOSURE}
        if getattr(config, "evaluation_warmup_seconds", None):
            timing = cluster.native_warmup_timing(run_id)
            if timing:
                detail["warmup_timing"] = timing
        return detail

    @staticmethod
    def _result(state, value, stream, run_id):
        result = json.loads(state["result"]) if state["result"] is not None else None
        if result is None:
            return None
        if result.get("sha256") != digest({k: v for k, v in result.items() if k != "sha256"}):
            raise HTTPException(409, "结果摘要与内容不符")
        if (result["sha256"] != state["sha256"] or result["preflight_sha256"] != value["preflight"]["sha256"]
                or result["plan_sha256"] != value["plan"]["sha256"] or result["run_id"] != run_id
                or result["execution_id"] != value["id"] or result["stream_id"] != stream["stream_id"]):
            raise HTTPException(409, "结果与冻结执行身份不符")
        case_ids = [case["case_id"] for case in result["cases"]]
        if (case_ids != stream["case_ids"][:len(case_ids)]
                or (result["status"] == "completed" and case_ids != stream["case_ids"])):
            raise HTTPException(409, "结果案例范围与冻结执行不符")
        return result

    def video(self, identifier, stream_id, run_id, case_id, camera):
        detail = self.attempt(identifier, stream_id, run_id)
        if detail["run_deleted"]:
            raise HTTPException(410, "此尝试的录像已随运行记录删除")
        result = detail["result"]
        case = next((row for row in result["cases"] if row["case_id"] == case_id), None) if result else None
        video = self.video_artifact(case, camera) if case else None
        if video is None:
            raise HTTPException(404, "此案例没有已登记的相机录像")
        path = Path(video["path"])
        root = self.manager.directory / "runs" / run_id / "native"
        files = getattr(self.manager, "domain_files", None)
        if files is not None:
            # Frozen historical receipts may name an old controller root. Use the
            # registered run-relative member and still verify its size and SHA below.
            parts = path.parts
            anchors = [i for i in range(len(parts) - 3) if parts[i:i + 3] == ("runs", run_id, "native")]
            if not path.is_absolute() or ".." in parts or len(anchors) != 1:
                raise HTTPException(409, "录像不属于此运行的原生目录")
            path = root.joinpath(*parts[anchors[0] + 3:])
            if not files.hydrate(path):
                raise HTTPException(409, "此录像没有匹配的封存版本")
        if (path.resolve() != path or not path.is_relative_to(root) or not path.is_file()
                or path.stat().st_size != video["size_bytes"]):
            raise HTTPException(409, "录像路径或大小与案例证据不符")
        before = file_stamp(path)
        def check():
            sha = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024**2), b""):
                    sha.update(block)
            if sha.hexdigest() != video["sha256"] or before != file_stamp(path):
                raise HTTPException(409, "录像内容已变化")
            return True
        self._video_checks.get((str(path), video["sha256"], before), check)
        if before != file_stamp(path):
            raise HTTPException(409, "录像内容已变化")
        return path

    def log_tail(self, identifier, stream_id, run_id, channel):
        """Read a bounded diagnostic snapshot, never a scoring/progress source."""
        if channel not in {"native", "policy"}:
            raise HTTPException(404, "未知原生日志通道")
        _, detail = self._attempt_record(identifier, stream_id, run_id)
        if detail["run_deleted"]:
            raise HTTPException(410, "此尝试的运行产物已删除")
        path = self.manager.directory / "runs" / run_id / "native" / f"{channel}.log"
        if path.resolve() != path or path.is_symlink():
            raise HTTPException(409, "原生日志路径无效")
        response = {"run_id": run_id, "channel": channel, "available": False,
                    "size_bytes": 0, "tail_bytes": 0, "truncated": False, "text": ""}
        files = getattr(self.manager, "domain_files", None)
        if files is not None and not files.hydrate(path):
            return response
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return response
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise HTTPException(409, "原生日志必须为普通文件")
            start = max(0, info.st_size - LOG_TAIL_BYTES)
            stream.seek(start)
            # Snapshot size bounds reads even while the child appends output.
            content = stream.read(min(info.st_size, LOG_TAIL_BYTES))
        return {**response, "available": True, "size_bytes": info.st_size,
                "tail_bytes": len(content), "truncated": start > 0,
                "text": content.decode("utf-8", errors="replace")}
