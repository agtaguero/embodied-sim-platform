"""Finite local batches of immutable child plans and recoverable dispatch intents."""
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import threading
import time
import uuid

from fastapi import HTTPException

from local_platform.persistence.domain import connect_domain, local_schema
from local_platform.native.content import digest
from local_platform.worker_resources import remote_dispatch_limit
from .adapters import MemberAdapters, OUTCOMES, error_text
from .models import BatchRequest


ACTIVE = {"RUNNING", "CANCELLING"}
BUDGET_NOTES = [
    "初始子计划预算合计是计划规模；每次生成提交或重试重新预留其 max_bytes。",
    "输出额度不等于全部物理磁盘占用，不包含所有中间文件、日志、缓存或模型；原子服务继续执行自身存储门禁。",
    "累计活动时间包含排队、控制服务停机和恢复核对，人工停止后的暂停不计时；截止后取消并等待实际收尾。",
    "未指定在途上限时按当前资源池派发；每个成员仍须领取 CPU 与所需 GPU，单任务不拆分到多卡。",
    "成功示范与源轨迹回放分开计量；同源家族不会因重复执行成为新的独立来源。",
]


def now():
    return datetime.now(timezone.utc).isoformat()


def public_member(member):
    return {key: deepcopy(value) for key, value in member.items() if not key.startswith("_")}


class BatchService:
    def __init__(self, manager, generation, data_assets, dataset_assets, resource_repo, gate):
        self.manager, self.gate = manager, gate
        self._observed = {}
        self.adapters = MemberAdapters(generation, manager, data_assets, dataset_assets, resource_repo)
        self.directory = Path(manager.directory) / "generation-batches"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = connect_domain(self.directory / "batches.sqlite3", "batches")


        local_schema(self.db, """
            CREATE TABLE IF NOT EXISTS batches(
                id TEXT PRIMARY KEY,created_at TEXT NOT NULL,frozen TEXT NOT NULL,state TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS batch_history ON batches(created_at DESC, id DESC,
                json_extract(frozen,'$.name'), json_extract(state,'$.status'), json_extract(state,'$.archived'));
            CREATE TABLE IF NOT EXISTS batch_search(
                batch_id TEXT PRIMARY KEY REFERENCES batches(id) ON DELETE CASCADE, folded_name TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS claims(
                kind TEXT NOT NULL,plan_id TEXT NOT NULL,batch_id TEXT NOT NULL REFERENCES batches(id),
                PRIMARY KEY(kind,plan_id));
            CREATE TABLE IF NOT EXISTS commands(
                key TEXT PRIMARY KEY,batch_id TEXT NOT NULL,operation TEXT NOT NULL,request_sha256 TEXT NOT NULL);
        """)
        # Older snapshots have no Unicode search projection. Keep Python's casefold
        # semantics identical in SQLite and PostgreSQL, including non-ASCII names.
        with self.db:
            missing = self.db.execute("SELECT b.id,b.frozen FROM batches b LEFT JOIN batch_search s "
                                      "ON s.batch_id=b.id WHERE s.batch_id IS NULL")
            for batch_id, document in missing:
                self._index_name(batch_id, json.loads(document)["name"])
        self.ownership, self.thread = None, None
        self.stop, self.closed = threading.Event(), False
        self.clock = time.time
        gate.attach(self)

    def _index_name(self, identifier, name):
        self.db.execute("INSERT INTO batch_search(batch_id,folded_name) VALUES(?,?) ON CONFLICT DO NOTHING",
                        (identifier, (name + " " + identifier).casefold()))

    def _assert_owner(self):
        if self.ownership is None or self.closed or self.stop.is_set():
            raise HTTPException(503, "批次控制服务当前不可接收操作")
        self.manager.compute_lock.assert_owner()

    def _check_admission(self):
        if getattr(self.manager.compute_lock, "public_admission", False) is True:
            self.manager.compute_lock.check_writable()
        else:
            self._assert_owner()

    def start(self, *, background=True):
        with self.gate.lock:
            if self.ownership is not None:
                return
            if self.closed:
                raise RuntimeError("Closed batch service cannot restart")
            ownership = (self.directory / "controller.lock").open("a")
            try:
                fcntl.flock(ownership, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BaseException:
                ownership.close()
                raise RuntimeError("Another batch controller owns this directory")
            from local_platform.persistence.business_queue import for_capacity
            self.business_queue = for_capacity(self.manager.compute_lock)
            self.batch_owner = self.business_queue.own_lane("batch") if self.business_queue else None
            self.ownership = ownership
            self.stop.clear()
            # Only archived batches release their independent pins. Missing pins
            # on a live batch are an integrity error, never silently recreated.
            for row in self.db.execute("SELECT id,state FROM batches").fetchall():
                saved = json.loads(row["state"])
                if saved["archived"]:
                    self.adapters.unpin(row["id"])
                    with self.db:
                        self.db.execute("DELETE FROM claims WHERE batch_id=?", (row["id"],))
                elif saved.get("initializing"):
                    frozen, saved = self._load(row["id"])
                    try:
                        self._finish_initialization(frozen, saved)
                    except Exception as exc:
                        saved["reason"] = "批次冻结恢复失败：" + error_text(exc)
                        with self.db:
                            self._save(row["id"], saved)
            if background:
                self.thread = threading.Thread(target=self._loop, name="generation-batch-controller", daemon=True)
                self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=15)
        if self.thread and self.thread.is_alive():
            raise RuntimeError("Batch controller is still settling; retain ownership")
        with self.gate.lock:
            if self.closed:
                return
            # Active_since is deliberately preserved: downtime does not refund
            # the parent deadline or authorize replay of a completed candidate.
            self.db.close()
            if getattr(self, "batch_owner", None):
                self.business_queue.release_lane("batch")
                self.batch_owner = None
            if self.ownership:
                self.ownership.close()
                self.ownership = None
            self.closed = True

    def claimed_by(self, kind, plan_id):
        with self.gate.lock:
            if self.closed:
                raise HTTPException(503, "批次控制账本已停止")
            row = self.db.execute("SELECT batch_id FROM claims WHERE kind=? AND plan_id=?", (kind, plan_id)).fetchone()
            return row[0] if row else None

    @staticmethod
    def _key(key):
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 128):
            raise HTTPException(422, "幂等键长度应为 1–128")

    def _command(self, key, identifier, operation, request):
        self._key(key)
        if key is None:
            return False
        row = self.db.execute("SELECT * FROM commands WHERE key=?", (key,)).fetchone()
        if row:
            if (identifier is not None and row["batch_id"] != identifier) or row["operation"] != operation or row["request_sha256"] != digest(request):
                raise HTTPException(409, "同一幂等键不能用于不同批次或操作")
            return row["batch_id"]
        return False

    def _record_command(self, key, identifier, operation, request):
        if key:
            self.db.execute("INSERT INTO commands VALUES(?,?,?,?)", (key, identifier, operation, digest(request)))

    def _load(self, identifier):
        row = self.db.execute("SELECT frozen,state FROM batches WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, "批次不存在")
        frozen, state = json.loads(row[0]), json.loads(row[1])
        if frozen["plan_sha256"] != digest({key: value for key, value in frozen.items() if key != "plan_sha256"}):
            raise HTTPException(409, "冻结批次摘要改变")
        return frozen, state

    def _save(self, identifier, state):
        previous = self.db.execute("SELECT state FROM batches WHERE id=?", (identifier,)).fetchone()
        if previous is not None and json.loads(previous[0]) == state:
            return
        state["revision"] += 1
        self.db.execute("UPDATE batches SET state=? WHERE id=?", (json.dumps(state, allow_nan=False), identifier))

    def _elapsed(self, state):
        return state["elapsed_before_seconds"] + (max(0., self.clock() - state["active_since"]) if state["active_since"] is not None else 0.)

    def _halt(self, state, status, reason=None):
        state.update(status=status, reason=reason, elapsed_before_seconds=self._elapsed(state), active_since=None)

    @staticmethod
    def _page(items, page, page_size):
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
            raise HTTPException(422, "分页参数无效")
        total = len(items)
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        return {"items": items[(page - 1) * page_size:page * page_size], "total": total,
                "page": page, "pages": pages, "page_size": page_size}

    def options(self, *, page=1, page_size=50, kind=None, q=""):
        if kind not in {None, "generation"} or not isinstance(q, str) or len(q) > 200:
            raise HTTPException(422, "计划筛选参数无效")
        with self.gate.lock:
            items = []
            # One request-local ledger read, shared by all metadata rows. The
            # mutation gate keeps submissions stable during this listing; a
            # later preview/creation still performs its own current checks.
            job_error = None
            try:
                existing_job_plans = {job["plan_id"] for job in self.adapters.generation.list_jobs()["items"]}
            except (HTTPException, ValueError, KeyError, OSError) as exc:
                job_error = exc
            # Only immutable identity fields participate in search. Read live
            # claims, asset bindings and availability for the requested page.
            result = self._page(self.adapters.options(q, ids_only=job_error is not None), page, page_size)
            member_kind = "generation"
            for identifier in result["items"]:
                try:
                    if job_error is not None:
                        raise job_error
                    member = self.adapters.inspect(member_kind, identifier, existing_job_plans=existing_job_plans)
                    owner = self.claimed_by(member_kind, identifier)
                    member["claimed_by"] = owner
                    if owner:
                        member["reasons"].append("已由批次 " + owner + " 管理")
                    member["available"] = not member["reasons"]
                    value = public_member(member)
                except (HTTPException, ValueError, KeyError, OSError) as exc:
                    value = {"kind": member_kind, "plan_id": identifier, "name": identifier,
                             "available": False, "reasons": [error_text(exc)], "claimed_by": self.claimed_by(member_kind, identifier)}
                items.append(value)
            return dict(result, items=items)

    def _preview(self, request):
        request = BatchRequest.model_validate(request).model_dump(mode="json")
        members, reasons, families = [], [], {}
        for ref in request["members"]:
            try:
                item = self.adapters.inspect(ref["kind"], ref["plan_id"], ref["expected_sha256"])
                item["claimed_by"] = self.claimed_by(ref["kind"], ref["plan_id"])
                if item["claimed_by"]:
                    item["reasons"].append("子计划已由批次 " + item["claimed_by"] + " 管理")
                split = item["_plan"]["request"]["split"]
                source_families = item["_source_families"] + [episode["source_family_id"] for episode in item["_plan"].get("source", {}).get("manifest", {}).get("episodes", [])]
                for family in source_families:
                    if families.get(family, split) != split:
                        item["reasons"].append("同一源家族不能跨批次成员的数据划分")
                    families[family] = split
                item["available"] = not item["reasons"]
                reasons.extend(ref["plan_id"] + ": " + reason for reason in item["reasons"])
                members.append(item)
            except (HTTPException, ValueError, KeyError, OSError) as exc:
                reason = error_text(exc)
                reasons.append(ref["plan_id"] + ": " + reason)
                members.append({**ref, "available": False, "reasons": [reason]})
        initial = sum(item.get("initial_output_bytes", 0) for item in members)
        budgets = {"max_inflight": request["max_inflight"], "max_elapsed_seconds": request["max_elapsed_seconds"],
            "max_dispatches": request["max_dispatches"] or len(members),
            "max_reserved_output_bytes": request["max_reserved_output_bytes"] or initial,
            "initial_output_bytes": initial}
        if budgets["max_dispatches"] < len(members):
            reasons.append("派发额度不足以启动全部初始成员")
        if budgets["max_reserved_output_bytes"] < initial:
            reasons.append("输出额度不足以预留全部初始成员预算")
        return request, {"status": "BLOCKED" if reasons else "READY", "reasons": reasons,
            "members": members, "budgets": budgets, "budget_notes": BUDGET_NOTES}

    def preview(self, request):
        with self.gate.lock:
            _, result = self._preview(request)
            return {**result, "members": [public_member(member) for member in result["members"]]}

    def create(self, request, key=None):
        request = BatchRequest.model_validate(request).model_dump(mode="json")
        with self.gate.lock:
            self._check_admission()
            previous = self._command(key, None, "create", request)
            if previous:
                frozen, saved = self._load(previous)
                if saved.get("initializing"):
                    self._finish_initialization(frozen, saved)
                return self.get(previous)
            _, preview = self._preview(request)
            if preview["status"] != "READY":
                raise HTTPException(409, {"message": "批次预检未通过", "reasons": preview["reasons"]})
            identifier = "gbatch-" + uuid.uuid4().hex
            frozen = {"schema_version": "generation-batch.v1", "id": identifier, "created_at": now(),
                      "name": request["name"], "members": preview["members"], "budgets": preview["budgets"]}
            frozen["plan_sha256"] = digest(frozen)
            state = {"status": "BLOCKED", "archived": False, "initializing": True, "reason": "建立批次输入保护引用中", "revision": 0,
                "epoch": 0, "elapsed_before_seconds": 0., "active_since": None,
                "usage": {"dispatches": 0, "reserved_output_bytes": 0},
                "members": [{"intent": None, "current_job_id": None, "job_ids": [], "eligible_epoch": 0,
                    "observation": {"status": "PENDING", "settled": True}} for _ in frozen["members"]]}
            with self.db:
                self.db.execute("INSERT INTO batches VALUES(?,?,?,?)", (identifier, frozen["created_at"], json.dumps(frozen), json.dumps(state)))
                self._index_name(identifier, frozen["name"])
                for member in frozen["members"]:
                    self.db.execute("INSERT INTO claims VALUES(?,?,?)", (member["kind"], member["plan_id"], identifier))
                self._record_command(key, identifier, "create", request)
            try:
                self._finish_initialization(frozen, state)
            except BaseException:
                self.adapters.unpin(identifier)
                with self.db:
                    self.db.execute("DELETE FROM commands WHERE batch_id=?", (identifier,))
                    self.db.execute("DELETE FROM claims WHERE batch_id=?", (identifier,))
                    self.db.execute("DELETE FROM batches WHERE id=?", (identifier,))
                raise
            return self.get(identifier)

    def _finish_initialization(self, frozen, state):
        identifier = frozen["id"]
        for member in frozen["members"]:
            current = self.adapters.inspect(member["kind"], member["plan_id"], member["expected_sha256"])
            if current["reasons"] or current["_resource_refs"] != member["_resource_refs"] or current["_source_version"] != member["_source_version"]:
                raise HTTPException(409, "冻结期间子计划或输入版本发生变化")
            self.adapters.pin(identifier, member)
        state.update(status="READY", initializing=False, reason=None)
        with self.db:
            self._save(identifier, state)

    def _actions(self, frozen, state):
        if any(member["kind"] != "generation" for member in frozen["members"]):
            return []  # Retired mixed batches remain read-only audit records.
        if state["archived"]:
            return []
        if state["status"] == "READY":
            return ["start", "cancel", "archive"]
        if state["status"] in ACTIVE:
            return ["cancel"] if state["status"] == "RUNNING" else []
        actions = ["archive"]
        if state["status"] != "COMPLETE" and self._elapsed(state) < frozen["budgets"]["max_elapsed_seconds"] and state["usage"]["dispatches"] < frozen["budgets"]["max_dispatches"]:
            actions.insert(0, "resume")
        return actions

    def get(self, identifier, *, include_capacity=True):
        with self.gate.lock:
            frozen, state = self._load(identifier)
            members, units, families = [], {}, set()
            outcomes = dict.fromkeys(OUTCOMES, 0)
            for member, entry in zip(frozen["members"], state["members"]):
                observed = entry["observation"]
                produced = observed.get("published_episodes", 0) if member["kind"] == "model" else observed.get("accepted_episodes", 0)
                summary = units.setdefault(member["target_unit"], {"unit": member["target_unit"], "target": 0, "produced": 0, "shortfall": 0})
                summary["target"] += member["target_episodes"]
                summary["produced"] += produced
                summary["shortfall"] += max(0, member["target_episodes"] - produced)
                families.update(observed.get("source_family_ids", []))
                for outcome in OUTCOMES:
                    outcomes[outcome] += observed.get("outcomes", {}).get(outcome, 0)
                members.append({**public_member(member), **deepcopy(observed),
                    "current_job_id": entry["current_job_id"], "shortfall": max(0, member["target_episodes"] - produced),
                    "attempted_candidates": observed.get("attempted_candidates", 0),
                    "accepted_episodes": observed.get("accepted_episodes", 0), "published_episodes": observed.get("published_episodes", 0),
                    "outcomes": observed.get("outcomes", dict.fromkeys(OUTCOMES, 0)), "outputs": observed.get("outputs", []),
                    "child_jobs": observed.get("child_jobs", []), "attempts": observed.get("attempts", [])})
            return {key: deepcopy(frozen[key]) for key in ("id", "name", "created_at", "plan_sha256", "budgets")} | {
                "retired": any(member["kind"] != "generation" for member in frozen["members"]),
                "status": state["status"], "archived": state["archived"], "revision": state["revision"], "epoch": state["epoch"],
                "reason": state["reason"], "elapsed_seconds": self._elapsed(state), "usage": deepcopy(state["usage"]),
                "members": members, "totals": {"by_unit": list(units.values()), "unique_source_families": len(families),
                    "attempted_candidates": sum(item["attempted_candidates"] for item in members), "outcomes": outcomes},
                "available_actions": self._actions(frozen, state), "budget_notes": BUDGET_NOTES,
                **({"capacity": self.manager.compute_lock.snapshot()} if include_capacity else {})}

    def list(self, *, page=1, page_size=20, status=None, archived=None, q=""):
        where = " WHERE 1=1"
        args = []
        for field, value in (('status', status), ('archived', archived)):
            if value is not None:
                if field == "archived":
                    where += " AND CAST(json_extract(state,'$.archived') AS INTEGER)=?"
                    args.append(int(value))
                else:
                    where += " AND json_extract(state,'$.status')=?"
                    args.append(value)
        if q:
            where += " AND id IN (SELECT batch_id FROM batch_search WHERE instr(folded_name,?)>0)"
            args.append(q.casefold())
        with self.gate.lock:
            result = self._history_page('SELECT id,created_at FROM batches' + where, args, page, page_size)
            capacity = self.manager.compute_lock.snapshot() if result['items'] else None
            result['items'] = [dict(self.get(row['id'], include_capacity=False), capacity=capacity) for row in result['items']]
            return result

    def _history_page(self, query, args, page, page_size):
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
            raise HTTPException(422, "分页参数无效")
        total = self.db.execute('SELECT COUNT(*) FROM (' + query + ') AS matching_rows', args).fetchone()[0]
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        rows = self.db.execute(query + ' ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?',
                               (*args, page_size, (page - 1) * page_size)).fetchall()
        return dict(items=rows, total=total, pages=pages, page=page, page_size=page_size)

    def task_page(self, kind, q, page, page_size, status=None, *, archived=None):
        # Only batches can be archived. Ordinary jobs remain in the active history.
        if kind == 'generation' and archived:
            return self._page([], page, page_size)
        sources, args = [], []
        if kind != 'batch' and not archived:
            jobs = {row['id']: row for row in self.adapters.generation.job_summaries()}
            sources.append("""SELECT json_extract(value,'$.id') id, json_extract(value,'$.recipe_id') name,
                json_extract(value,'$.created_at') created_at,'generation' kind,
                json_extract(value,'$.status') task_status,json_extract(value,'$.folded_name') folded_name FROM json_each(?)""")
            args.append(json.dumps([dict(row, folded_name=(row["recipe_id"] + " " + row["id"]).casefold())
                                    for row in jobs.values()]))
        if kind != 'generation':
            batches = ("SELECT b.id,json_extract(b.frozen,'$.name') name,b.created_at,'batch' kind, "
                       "json_extract(b.state,'$.status') task_status,s.folded_name "
                       "FROM batches b JOIN batch_search s ON s.batch_id=b.id")
            if archived is not None:
                batches += " WHERE CAST(json_extract(b.state,'$.archived') AS INTEGER)=?"
                args.append(int(archived))
            sources.append(batches)
        query = 'SELECT id,name,created_at,kind FROM (' + ' UNION ALL '.join(sources) + ') AS search_items'
        conditions = []
        if q.strip():
            conditions.append("instr(folded_name,?)>0")
            args.append(q.strip().casefold())
        if status:
            conditions.append("task_status IN (?,?)")
            args.extend((status, "COMPLETE" if status == "succeeded" else status.upper()))
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        with self.gate.lock:
            result = self._history_page(query, args, page, page_size)
            items = []
            for row in result['items']:
                if row['kind'] == 'generation':
                    items.append(dict(jobs[row['id']], kind='generation'))
                else:
                    batch = self.get(row['id'], include_capacity=False)
                    items.append({**dict(row), 'status': batch['status'], 'archived': batch['archived'],
                        'units': batch['totals']['by_unit'],
                        'outputs': [out for member in batch['members'] for out in member['outputs']]})
            return dict(result, items=items)

    def _validate_members(self, identifier, frozen):
        for member in frozen["members"]:
            current = self.adapters.inspect(member["kind"], member["plan_id"], member["expected_sha256"], fresh=False)
            if current["reasons"]:
                raise HTTPException(409, "; ".join(current["reasons"]))
            if current["_resource_refs"] != member["_resource_refs"] or current["_source_version"] != member["_source_version"]:
                raise HTTPException(409, "批次输入保护引用身份改变")
            if self.claimed_by(member["kind"], member["plan_id"]) != identifier:
                raise HTTPException(409, "批次成员所有权缺失")
            self.adapters.check_pins(identifier, member)

    def action(self, identifier, operation, key=None):
        if operation not in {"start", "resume", "cancel", "archive"}:
            raise HTTPException(422, "未知批次操作")
        with self.gate.as_owner(identifier):
            self._check_admission()
            frozen, state = self._load(identifier)
            if any(member["kind"] != "generation" for member in frozen["members"]):
                raise HTTPException(409, "通用模型采集批次已退役，仅保留历史记录与引用")
            request = {"id": identifier, "operation": operation}
            if self._command(key, identifier, operation, request):
                if operation == "archive":
                    self.adapters.unpin(identifier)
                    with self.db:
                        self.db.execute("DELETE FROM claims WHERE batch_id=?", (identifier,))
                return self.get(identifier)
            frozen, state = self._load(identifier)
            if state["archived"]:
                if operation != "archive":
                    raise HTTPException(409, "批次已归档")
            elif operation in {"start", "resume"}:
                if operation == "start" and state["status"] in ACTIVE | {"COMPLETE"}:
                    pass
                else:
                    allowed = state["status"] == "READY" if operation == "start" else state["status"] not in ACTIVE | {"READY", "COMPLETE"}
                    if not allowed:
                        raise HTTPException(409, "当前批次状态不允许该操作")
                    self._validate_members(identifier, frozen)
                    if self._elapsed(state) >= frozen["budgets"]["max_elapsed_seconds"]:
                        raise HTTPException(409, "冻结批次累计时间预算已耗尽")
                    if state["usage"]["dispatches"] >= frozen["budgets"]["max_dispatches"]:
                        raise HTTPException(409, "冻结批次派发次数预算已耗尽")
                    eligible = []
                    for member, entry in zip(frozen["members"], state["members"]):
                        if entry.get("intent") and entry["intent"]["status"] == "pending":
                            raise HTTPException(409, "尚有未核定派发意图，请等待控制器核对")
                        if not entry["observation"].get("settled", True):
                            raise HTTPException(409, "子任务仍在收尾，不能恢复")
                        eligible.append(self.adapters.can_resume(member, entry))
                    if not any(eligible):
                        raise HTTPException(409, "没有可恢复成员；子计划目标已满足或其冻结预算已耗尽")
                    state.update(status="RUNNING", active_since=self.clock(), epoch=state["epoch"] + 1, reason=None)
                    for entry, selected in zip(state["members"], eligible):
                        entry["eligible_epoch"] = state["epoch"] if selected else 0
            elif operation == "cancel":
                if state["status"] in ACTIVE:
                    state.update(status="CANCELLING", reason="user_cancelled")
                elif state["status"] == "READY":
                    self._halt(state, "CANCELLED", "user_cancelled")
                    for entry in state["members"]:
                        entry["observation"].update(status="CANCELLED", settled=True)
            elif operation == "archive":
                if state["status"] in ACTIVE or any(not entry["observation"].get("settled", True) for entry in state["members"]):
                    raise HTTPException(409, "批次子任务仍在执行或收尾，不能归档")
                state["archived"] = True
            with self.db:
                self._save(identifier, state)
                self._record_command(key, identifier, operation, request)
            if operation == "archive":
                self.adapters.unpin(identifier)
                with self.db:
                    self.db.execute("DELETE FROM claims WHERE batch_id=?", (identifier,))
            return self.get(identifier)

    def _acknowledge(self, entry, child_id):
        entry["intent"]["status"] = "acknowledged"
        if child_id not in entry["job_ids"]:
            entry["job_ids"].append(child_id)
        entry["current_job_id"] = child_id

    def _new_intent(self, identifier, frozen, state, index):
        member, entry = frozen["members"][index], state["members"][index]
        reserve = member["initial_output_bytes"]
        if state["usage"]["dispatches"] >= frozen["budgets"]["max_dispatches"]:
            return "max_dispatches"
        if state["usage"]["reserved_output_bytes"] + reserve > frozen["budgets"]["max_reserved_output_bytes"]:
            return "max_reserved_output_bytes"
        retry_of = entry["current_job_id"]
        operation = "retry" if retry_of else "submit"
        intent = {"key": "batch-" + digest([identifier, index, state["epoch"], state["usage"]["dispatches"]]),
                  "operation": operation, "retry_of": retry_of, "status": "pending", "created_at": now()}
        entry.update(intent=intent, eligible_epoch=0)
        entry["observation"] = {**entry["observation"], "status": "DISPATCHING", "settled": False, "reason": None}
        state["usage"]["dispatches"] += 1
        state["usage"]["reserved_output_bytes"] += reserve
        with self.db:
            self._save(identifier, state)
        return None

    def _refresh(self, member, entry, *, cancelling=False):
        intent = entry.get("intent")
        if intent and intent["status"] == "pending":
            existing = self.adapters.reconcile(member, intent)
            if existing:
                self._acknowledge(entry, existing)
            elif cancelling:
                # Local synchronous calls have no outstanding network request:
                # absence from the durable child ledger proves no child exists.
                intent["status"] = "abandoned"
                entry["observation"].update(status="CANCELLED", settled=True, reason="cancelled_before_dispatch")
                return
        if intent and intent["status"] == "acknowledged":
            if cancelling:
                self.adapters.cancel(member, entry)
            token = self.adapters.observation_token(entry)
            job_id = entry.get("current_job_id")
            if entry["observation"].get("settled") and self._observed.get(job_id) == token:
                return
            entry["observation"] = self.adapters.observe(member, entry)
            if entry["observation"].get("settled"):
                self._observed[job_id] = token
                if len(self._observed) > 1024:
                    self._observed.pop(next(iter(self._observed)))
        elif cancelling and intent is None:
            entry["observation"].update(status="CANCELLED", settled=True)

    def tick(self, identifier):
        from local_platform.persistence.business_queue import executing
        queue = getattr(self, "business_queue", None)
        if queue is None:
            return self._tick(identifier)
        row = queue.claim("batch", self.batch_owner, source=identifier) or queue.latest("batch", identifier)
        if row and row["state"] in {"DISPATCHED", "ACTIVE", "CANCELLING"}:
            with executing(row["id"], self.batch_owner):
                return self._tick(identifier)
        return self.get(identifier)

    def _tick(self, identifier):
        with self.gate.as_owner(identifier):
            self._assert_owner()
            frozen, state = self._load(identifier)
            if any(member["kind"] != "generation" for member in frozen["members"]):
                if state["status"] in ACTIVE:
                    self._halt(state, "BLOCKED", "retired_model_collection")
                    with self.db:
                        self._save(identifier, state)
                return self.get(identifier)
            if state["status"] not in ACTIVE or state["archived"]:
                return self.get(identifier)
            if state["status"] == "RUNNING" and self._elapsed(state) >= frozen["budgets"]["max_elapsed_seconds"]:
                state.update(status="CANCELLING", reason="max_elapsed_seconds")
            cancelling = state["status"] == "CANCELLING"
            # Persist cancellation before any child mutation or crash boundary.
            with self.db:
                self._save(identifier, state)
            for member, entry in zip(frozen["members"], state["members"]):
                try:
                    self._refresh(member, entry, cancelling=cancelling)
                except Exception as exc:
                    entry["observation"].update(reason=error_text(exc), status="ATTENTION", settled=False)
            if not cancelling:
                limit = frozen["budgets"]["max_inflight"]
                for index, (member, entry) in enumerate(zip(frozen["members"], state["members"])):
                    if self._elapsed(state) >= frozen["budgets"]["max_elapsed_seconds"]:
                        state.update(status="CANCELLING", reason="max_elapsed_seconds")
                        break
                    intent = entry.get("intent")
                    if intent is None or intent["status"] != "pending":
                        if entry["eligible_epoch"] != state["epoch"]:
                            continue
                        inflight = sum(not item["observation"].get("settled", True) for item in state["members"])
                        if limit is None:
                            cluster = self.manager.cluster_execution
                            if cluster is not None:
                                limit = remote_dispatch_limit(cluster)
                            else:
                                capacity = self.manager.compute_lock.snapshot()
                                limit = max(1, capacity["cpu_slots"] // capacity["task_cpu_slots"])
                        if inflight >= limit:
                            continue
                        reason = self._new_intent(identifier, frozen, state, index)
                        if reason:
                            state.update(status="CANCELLING", reason=reason)
                            break
                    try:
                        self.adapters.check_pins(identifier, member)
                        current = self.adapters.inspect(member["kind"], member["plan_id"], member["expected_sha256"], fresh=False)
                        if current["reasons"]:
                            raise HTTPException(409, "; ".join(current["reasons"]))
                        child_id = self.adapters.dispatch(member, entry["intent"])
                        self._acknowledge(entry, child_id)
                        entry["observation"] = self.adapters.observe(member, entry)
                    except HTTPException as exc:
                        existing = self.adapters.reconcile(member, entry["intent"])
                        if existing:
                            self._acknowledge(entry, existing)
                            entry["observation"].update(status="ATTENTION", settled=False, reason=error_text(exc))
                        else:
                            entry["intent"]["status"] = "failed"
                            entry["observation"].update(status="BLOCKED", settled=True, reason=error_text(exc))
                    except Exception as exc:
                        # Keep the same intent and reserved budget until the
                        # authoritative ledger establishes whether it happened.
                        entry["observation"].update(status="ATTENTION", settled=False, reason=error_text(exc))
                    with self.db:
                        self._save(identifier, state)
            settled = all(entry["observation"].get("settled", True) for entry in state["members"])
            pending = any(entry["eligible_epoch"] == state["epoch"] for entry in state["members"])
            if state["status"] == "CANCELLING" and settled:
                self._halt(state, "CANCELLED" if state["reason"] == "user_cancelled" else "BUDGET_EXHAUSTED", state["reason"])
            elif state["status"] == "RUNNING" and settled and not pending:
                complete = all((entry["observation"].get("published_episodes", 0) if member["kind"] == "model" else entry["observation"].get("accepted_episodes", 0)) >= member["target_episodes"] and entry["observation"]["status"] in {"succeeded", "COMPLETE"} for member, entry in zip(frozen["members"], state["members"]))
                blocked = any(entry["observation"]["status"] == "BLOCKED" for entry in state["members"])
                self._halt(state, "COMPLETE" if complete else "BLOCKED" if blocked else "PARTIAL", None if complete else "成员未达到全部目标；保留实际产量和停止原因，需显式恢复")
            with self.db:
                self._save(identifier, state)
            return self.get(identifier)

    def _loop(self):
        while not self.stop.wait(.25):
            with self.gate.lock:
                ids = [row[0] for row in self.db.execute("SELECT id FROM batches WHERE json_extract(state,'$.status') IN ('RUNNING','CANCELLING')")]
            for identifier in ids:
                if self.stop.is_set():
                    break
                try:
                    self.tick(identifier)
                except Exception as exc:
                    with self.gate.lock:
                        _, state = self._load(identifier)
                        # Unknown child ownership is never converted to a
                        # completed/blocked batch that could release its pins.
                        state["reason"] = error_text(exc)
                        with self.db:
                            self._save(identifier, state)
