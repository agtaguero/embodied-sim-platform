"""Translate existing ledgers without changing their execution or output units."""
from copy import deepcopy
import json

from fastapi import HTTPException

from ..generation.dataset import digest, read_json
from ..generation.service import TERMINAL as GENERATION_TERMINAL
from ..generation_workbench import scope_decisions


OUTCOMES = ("SUCCESS", "TASK_FAILURE", "EXECUTION_ERROR")


def error_text(exc):
    return str(exc.detail if isinstance(exc, HTTPException) else exc)[-1000:]


class MemberAdapters:
    def __init__(self, generation, model, manager, assets, published, resource_repo):
        self.generation, self.model, self.manager = generation, model, manager
        self.assets, self.published, self.resources = assets, published, resource_repo

    def plan(self, kind, identifier):
        if kind == "generation":
            with self.generation.lock:
                plan = self.generation.plan(identifier)
                if plan.get("sha256") != digest({k: v for k, v in plan.items() if k != "sha256"}):
                    raise HTTPException(409, "冻结生成计划摘要无效")
                archive = self.generation.root / "archived-plans.json"
                archived = identifier in read_json(archive) if archive.exists() else False
                return deepcopy(plan), {"status": plan["status"], "archived": archived}
        with self.model.lock:
            plan, state = self.model._load(identifier)
            return deepcopy(plan), deepcopy(state)

    def inspect(self, kind, identifier, expected=None, *, fresh=True):
        plan, state = self.plan(kind, identifier)
        recipe, request = plan.get("recipe", {}), plan["request"]
        checksum = plan["sha256"] if kind == "generation" else plan["plan_sha256"]
        method = recipe.get("method")
        route = "model" if kind == "model" else {"DEMO_AUGMENT": "augmentation", "SOURCE_REPLAY": "replay"}.get(method, "expert")
        unit = "complete_rollouts" if kind == "model" else "replayed_episodes" if route == "replay" else "successful_demonstrations"
        binding = plan.get("resource_binding") or {}
        instances = binding.get("instances", [])
        refs = [item["instance"] for item in instances]
        inputs = [{"kind": "instance", "id": ref["resource_id"], "version_id": ref["version_id"], "sha256": ref["content_sha256"]} for ref in refs]
        if kind == "model":
            inputs.append({"kind": "model", "id": plan["model_id"]})
        source = plan.get("source") or {}
        if source:
            inputs.append({"kind": "dataset", "id": source["dataset_id"], "sha256": source["manifest"]["sha256"]})
        reasons = []
        if expected is not None and checksum != expected:
            reasons.append("所选计划摘要已改变")
        if state.get("archived"):
            reasons.append("子计划已归档")
        if fresh:
            if state["status"] != "READY":
                reasons.append("仅就绪且未执行的冻结计划可加入新批次")
            if kind == "generation":
                if any(job["plan_id"] == identifier for job in self.generation.list_jobs()["items"]):
                    reasons.append("生成计划已有作业，请恢复其原批次")
            elif self.model._attempts(identifier):
                reasons.append("模型计划已有候选账本，请恢复其原批次")
        benchmark = recipe.get("benchmark_id", plan.get("benchmark_id"))
        if any(item["benchmark_id"] == benchmark and item["state"] == "user_deferred" for item in scope_decisions()):
            reasons.append("该 Benchmark 已由用户暂缓")
        # Compare immutable documents only. Runtime/file validation remains the
        # selected child's normal submission gate, never a catalog refresh.
        with self.resources.lock:
            for ref in refs:
                row = self.resources.db.execute("SELECT document FROM versions WHERE id=?", (ref["version_id"],)).fetchone()
                if row is None or json.loads(row[0]).get("content_sha256") != ref["content_sha256"]:
                    reasons.append("固定实例版本缺失或摘要改变")
        source_version = None
        if source:
            with self.assets.repository.lock:
                row = self.assets.repository.db.execute(
                    "SELECT m.version_id,m.manifest_sha256,v.archived FROM managed_bindings m JOIN versions v ON v.id=m.version_id WHERE m.dataset_id=?",
                    (source["dataset_id"],)).fetchone()
                if row is None:
                    reasons.append("源数据集尚未关联数据资产版本；请先在数据集管理登记已有数据集")
                elif row["manifest_sha256"] != source["manifest"]["sha256"] or row["archived"]:
                    reasons.append("源数据资产版本已归档或摘要改变")
                else:
                    source_version = row["version_id"]
        task = recipe.get("task_id", plan.get("task_id"))
        if task is None and instances:
            task = instances[0].get("task", {}).get("resource_id")
        return {"kind": kind, "plan_id": identifier, "expected_sha256": checksum,
            "name": request.get("name") or recipe.get("name") or recipe.get("id") or identifier,
            "task_id": task, "route": route, "target_unit": unit, "target_episodes": request["target_episodes"],
            "initial_output_bytes": request["max_bytes"] if kind == "generation" else request["max_storage_bytes"],
            "initial_wall_seconds": request["max_wall_seconds"] if kind == "generation" else request["max_total_seconds"],
            "inputs": inputs, "archived": bool(state.get("archived")), "available": not reasons, "reasons": reasons,
            "_plan": plan, "_resource_refs": refs, "_source_version": source_version,
            "_source_families": [item["source_family_id"] for item in instances]}

    def options(self, kind=None):
        refs = []
        if kind in {None, "generation"}:
            paths = sorted((self.generation.root / "plans").glob("*.json"))
            if len(paths) > 10000:
                raise HTTPException(413, "生成计划目录超过当前索引上限")
            refs.extend(("generation", path.stem) for path in paths)
        if kind in {None, "model"}:
            with self.model.store.lock:
                rows = self.model.store.db.execute("SELECT id FROM model_generation_plans ORDER BY created_at DESC,id DESC LIMIT 10001").fetchall()
            if len(rows) > 10000:
                raise HTTPException(413, "模型计划目录超过当前索引上限")
            refs.extend(("model", row[0]) for row in rows)
        return refs

    def pin(self, owner, member):
        with self.resources.transaction():
            for ref in member["_resource_refs"]:
                row = self.resources.db.execute("SELECT document FROM versions WHERE id=?", (ref["version_id"],)).fetchone()
                if row is None or json.loads(row[0]).get("content_sha256") != ref["content_sha256"]:
                    raise HTTPException(409, "固定实例版本已变化，无法保护批次输入")
                self.resources.db.execute("INSERT OR IGNORE INTO resource_external_references VALUES(?,?,?)", ("generation_batch", owner, ref["version_id"]))
        version = member.get("_source_version")
        if version:
            # Match generation lifecycle's deletion order. A dataset cannot be
            # moved to trash between availability verification and the system pin.
            with self.generation.lock, self.published.lock, self.assets._transaction() as db:
                self.published.require_available(db, version)
                if self.assets._version(db, version)["archived"]:
                    raise HTTPException(409, "源数据资产版本已归档")
                db.execute("INSERT OR IGNORE INTO external_references VALUES(?,?,?)", (version, "GENERATION_BATCH", owner))

    def unpin(self, owner):
        with self.resources.transaction():
            self.resources.unpin("generation_batch", owner)
        with self.assets._transaction() as db:
            db.execute("DELETE FROM external_references WHERE owner_kind='GENERATION_BATCH' AND owner_id=?", (owner,))

    def check_pins(self, owner, member):
        with self.resources.lock:
            actual = {row[0] for row in self.resources.db.execute("SELECT target_id FROM resource_external_references WHERE owner_kind='generation_batch' AND owner_id=?", (owner,))}
        if not {ref["version_id"] for ref in member["_resource_refs"]}.issubset(actual):
            raise HTTPException(409, "批次固定实例保护引用缺失")
        if member.get("_source_version"):
            with self.assets.repository.lock:
                row = self.assets.repository.db.execute("SELECT 1 FROM external_references WHERE version_id=? AND owner_kind='GENERATION_BATCH' AND owner_id=?", (member["_source_version"], owner)).fetchone()
            if row is None:
                raise HTTPException(409, "批次源数据保护引用缺失")

    def reconcile(self, member, intent):
        """A durable intent may have reached its child before its response."""
        if member["kind"] == "model":
            receipt = self.model.get_control_receipt(intent["key"])
            if receipt:
                if receipt["plan_id"] != member["plan_id"] or receipt["operation"] != intent["operation"]:
                    raise HTTPException(409, "模型命令回执身份不符")
                return member["plan_id"]
            return None
        matches = [job for job in self.generation.list_jobs()["items"]
                   if job["plan_id"] == member["plan_id"] and job.get("retry_of") == intent.get("retry_of")]
        if len(matches) > 1:
            raise HTTPException(409, "同一生成意图存在多个作业")
        return matches[0]["id"] if matches else None

    def dispatch(self, member, intent):
        existing = self.reconcile(member, intent)
        if existing:
            return existing
        if member["kind"] == "model":
            operation = self.model.execute_plan if intent["operation"] == "execute" else self.model.resume
            operation(member["plan_id"], intent["key"])
            return member["plan_id"]
        if intent.get("retry_of"):
            return self.generation.retry(intent["retry_of"], intent["key"])["id"]
        return self.generation.submit(member["plan_id"], intent["key"])["id"]

    def cancel(self, member, state):
        if member["kind"] == "model":
            self.model.cancel(member["plan_id"])
        elif state.get("current_job_id"):
            self.generation.cancel(state["current_job_id"])

    def _leased(self, scope, identifiers):
        snapshot = self.manager.compute_lock.snapshot()
        return any(row.get("scope") == scope and row.get("run_id") in identifiers for row in snapshot.get("active", []))

    def observe(self, member, state):
        result = {"accepted_episodes": 0, "published_episodes": 0, "attempted_candidates": 0,
                  "outcomes": dict.fromkeys(OUTCOMES, 0), "outputs": [], "source_family_ids": [],
                  "settled": True, "child_jobs": [], "attempts": []}
        if member["kind"] == "model":
            plan = self.model.get_plan(member["plan_id"])
            attempts = plan["attempts"]
            run_ids = {item["run_id"] for item in attempts}
            with self.manager.proc_lock:
                busy = bool(run_ids.intersection(self.manager.executing))
            result.update(status=plan["status"], settled=plan["status"] not in {"RUNNING", "CANCELLING"} and not busy and not self._leased("run", run_ids),
                published_episodes=plan["published_episodes"], attempted_candidates=len(attempts),
                outcomes=plan["outcomes"], reason=plan.get("reason"), attempts=attempts)
            for attempt in attempts:
                if attempt.get("asset_version_id"):
                    result["outputs"].append({"asset_id": attempt.get("asset_id"), "asset_version_id": attempt["asset_version_id"], "sha256": attempt.get("manifest_sha256")})
                    frozen = member["_plan"]["resource_binding"]["instances"]
                    result["source_family_ids"].extend(item["source_family_id"] for item in frozen if item["instance"]["version_id"] == attempt["instance_version_id"])
            return result
        identifier = state.get("current_job_id")
        if not identifier:
            return dict(result, status="PENDING")
        with self.generation.lock:
            job = self.generation.job(identifier)
            if job["plan_id"] != member["plan_id"]:
                raise HTTPException(409, "生成作业与批次成员不匹配")
            busy = identifier in self.generation.processes or identifier in self.generation.executing
            candidates = self.generation._candidates(identifier)
            result.update(status=job["status"], settled=job["status"] in GENERATION_TERMINAL and not busy,
                attempted_candidates=job["attempted_candidates"], reason=job.get("error") or job.get("stopped_reason"))
            for candidate in candidates:
                outcome = {"accepted": "SUCCESS", "rejected": "TASK_FAILURE", "error": "EXECUTION_ERROR"}.get(candidate["status"], "EXECUTION_ERROR")
                result["outcomes"][outcome] += 1
            for job_id in state.get("job_ids", []):
                item = self.generation.job(job_id)
                result["child_jobs"].append({key: item.get(key) for key in ("id", "status", "retry_of", "accepted_episodes", "attempted_candidates")})
            if job.get("dataset_id"):
                dataset = self.generation.dataset(job["dataset_id"])
                if dataset.get("generation_id") != identifier or dataset.get("plan_sha256") != member["expected_sha256"]:
                    raise HTTPException(409, "已发布数据集与冻结计划不匹配")
                if job["status"] == "succeeded" and (dataset["status"] != "READY" or not dataset.get("native_success_verified") or dataset["accepted_episodes"] != member["target_episodes"]):
                    raise HTTPException(409, "生成成功状态缺少匹配的完整发布证据")
                result["accepted_episodes"] = dataset["accepted_episodes"]
                result["outputs"] = [{"dataset_id": dataset["id"], "sha256": dataset["sha256"]}]
                result["source_family_ids"] = sorted({episode["source_family_id"] for episode in dataset["episodes"]})
            elif job["status"] == "succeeded":
                raise HTTPException(409, "生成成功状态缺少数据集发布")
        result["settled"] = result["settled"] and not self._leased("generation", {identifier})
        return result

    def can_resume(self, member, state):
        observed = state.get("observation", {})
        if not state.get("intent"):
            return True
        if not observed.get("settled", False):
            return False
        count = observed.get("published_episodes", 0) if member["kind"] == "model" else observed.get("accepted_episodes", 0)
        if count >= member["target_episodes"]:
            return False
        request = member["_plan"]["request"]
        if observed.get("attempted_candidates", 0) >= request["max_candidates"]:
            return False
        if member["kind"] == "model":
            plan = self.model.get_plan(member["plan_id"])
            if plan["elapsed_seconds"] >= request["max_total_seconds"] or plan["reserved_storage_bytes"] + 2 * request["max_attempt_bytes"] > request["max_storage_bytes"]:
                return False
        return True
