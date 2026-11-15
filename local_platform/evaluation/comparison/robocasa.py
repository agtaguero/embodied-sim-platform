"""Read-only RoboCasa ordered streams in the shared comparison report format.

Only success and exact-horizon task failure consume a frozen case. Administrative
stops retain every attempt and the cursor; no candidate-seed admission is applied.
"""
from collections import defaultdict
from copy import deepcopy
import json
import re
from pathlib import Path

from local_platform.evaluation_protocols import digest
from local_platform.benchmarks.context import comparison_context, frozen_context
from local_platform.robocasa_execution.contract import PROFILES, IO_PROFILE
from local_platform.robocasa_execution.ledger import RoboCasaLedger, _token, _metadata, _references
from local_platform.robocasa_execution.policy import binding_identity
from local_platform.robocasa_execution.service import _store

SOURCE = "robocasa_native_stream"


def frozen(row, db):
    from local_platform.evaluation.comparison.service import _require, _check_digest, CASE_IDENTITY, DENOMINATORS
    value = json.loads(row["document"])
    _require(digest(value) == row["sha256"] and value["id"] == row["id"]
             and value["created_at"] == row["created_at"] and re.fullmatch(r"rce-[0-9a-f]{32}", value["id"])
             and type(value["capture"]) is bool, "RoboCasa 冻结定义与索引不一致")
    database = next(item[2] for item in db.execute("PRAGMA database_list") if item[1] == "main")
    files = _store(Path(database).parent / "robocasa-executions" / value["id"])
    documents = {}
    for role, filename in (("plan", "plan.json"), ("model", "model-binding.json"), ("runtime", "runtime.json")):
        reference = value[role + "_reference"]
        _require(reference["path"] == filename, "RoboCasa 冻结引用角色或路径不匹配")
        documents[role] = files.read_json(reference)
    plan, runtime = documents["plan"], documents["runtime"]
    _check_digest(plan, "RoboCasa 冻结计划")
    configs = plan["configurations"]
    seeds = configs[0]["eval_seeds"]
    _require(plan["protocol"]["id"] in PROFILES and seeds == sorted(set(seeds)) and seeds
             and all(type(seed) is int and 0 <= seed < 2**31 for seed in seeds)
             and all(c["eval_seeds"] == seeds and 1 <= c["episodes"] <= 50 for c in configs),
             "RoboCasa 冻结种子或槽位前缀无效")
    ordered = [{**{key: deepcopy(case[key]) for key in ("case_id", "configuration_id", "task_id", "eval_seed", "episode_index", "scenario")},
                "max_steps": config["max_steps"]} for seed in seeds for config in configs for case in plan["cases"]
               if case["eval_seed"] == seed and case["configuration_id"] == config["id"]]
    contract = {"schema": "robocasa-reference-streams.v1", "protocol_id": plan["protocol"]["id"],
        "protocol_sha256": plan["protocol"]["sha256"], "plan_sha256": plan["sha256"],
        "split": configs[0]["groups"]["split"], "profile": IO_PROFILE,
        "task_order": [c["id"] for c in configs], "eval_seeds": seeds, "cases": ordered,
        "requested_cases": len(ordered), "official_cases_per_task": 50,
        "order": "seed_then_official_task_then_native_reset_slot",
        "numpy_seed_scope": "once_before_first_task_per_seed",
        "model_rng_scope": "one_fresh_key_0_stream_per_seed_across_tasks_and_episodes",
        "discarded_constructor_resets_per_task": 1, "reset_prefix_replay_without_actions_verified": False,
        "reference_pipeline_conformance": "NOT_VERIFIED", "official_score_available": False}
    contract["sha256"] = digest(contract)
    _require(plan["sha256"] == value["plan_sha256"] and contract["sha256"] == value["contract_sha256"]
             and contract["protocol_id"] == value["protocol_id"] and plan["classification"] == value["classification"],
             "RoboCasa 冻结计划或顺序合同不一致")
    _require(binding_identity(documents["model"]) == value["model_binding"]["identity_sha256"]
             and value["model_binding"]["model_id"] == value["model_id"], "RoboCasa 冻结模型身份不一致")
    _check_digest(runtime, "RoboCasa 冻结运行身份")
    _require(runtime["sha256"] == value["runtime_sha256"] and runtime["profile"] == IO_PROFILE
             and runtime["schema"] == "robocasa-execution-runtime.v1"
             and runtime["identity_scope"] in {"complete", "preconstruction"}
             and set(runtime["identities"]) == {case["task_id"] for case in contract["cases"]}, "RoboCasa 冻结运行身份不一致")
    for case in contract["cases"]:
        identity = runtime["identities"][case["task_id"]]
        _require(identity["task_id"] == case["task_id"] and identity["split"] == contract["split"]
                 and identity["horizon"] == case["max_steps"] and identity["profile"] == IO_PROFILE,
                 "RoboCasa 运行身份与任务条件不一致")
    configs = {item["id"]: item for item in plan["configurations"]}
    _require(len(configs) == len(plan["configurations"]) == plan["selected_configurations"], "RoboCasa 配置集合不一致")
    for config in configs.values():
        _check_digest(config, "RoboCasa 配置")
    ids, dimensions = [], set()
    for case in plan["cases"]:
        config = configs[case["configuration_id"]]
        _require(case["case_id"] == "case-" + digest({key: case[key] for key in CASE_IDENTITY})
                 and case["protocol_sha256"] == contract["protocol_sha256"]
                 and case["configuration_sha256"] == config["sha256"] and case["task_id"] == config["task_id"]
                 and case["groups"] == config["groups"] and case["episode_index"] == case["scenario"]["slot_index"],
                 "RoboCasa 案例身份不一致")
        ids.append(case["case_id"])
        dimensions.add((case["configuration_id"], case["eval_seed"], case["episode_index"]))
    expected = {(c["id"], seed, slot) for c in configs.values() for seed in c["eval_seeds"] for slot in range(c["episodes"])}
    _require(all(type(plan[key]) is int and plan[key] > 0 for key in DENOMINATORS)
             and dimensions == expected and len(ids) == len(set(ids)) == len(dimensions)
             and digest(ids) == plan["case_set_sha256"]
             and 1 <= len(ids) <= 2500 and len(ids) == plan["requested_cases"] == plan["effective_case_denominator"] == value["requested_cases"],
             "RoboCasa 原始案例集合或请求分母不一致")
    streams = {item["eval_seed"]: item for item in value["streams"]}
    task_count = len(contract["task_order"])
    official = task_count * 50 * len(streams)
    _require(len(streams) == len(value["streams"]) and list(streams) == contract["eval_seeds"]
             and value["official_denominator"] == official and plan["reference_selected_cases"] == task_count * 50
             and plan["requested_base_tasks"] == task_count and plan["protocol_expected_cases"] == 2500,
             "RoboCasa 种子流或每任务50次参考分母不一致")
    return value, plan, contract, configs, streams, runtime


def ledger_evidence(value, contract, streams, db):
    """Validate the complete attempt sequence against the frozen cursor prefix."""
    from local_platform.evaluation.comparison.service import _require
    histories, states, runs = {}, {}, {}
    for seed, stream in streams.items():
        sid = stream["stream_id"]
        expected_cases = [case for case in contract["cases"] if case["eval_seed"] == seed]
        _require(sid == "rca-" + digest([value["id"], seed]) and stream["requested_cases"] == len(expected_cases)
                 and stream["task_count"] == len(contract["task_order"])
                 and stream["official_denominator"] == stream["task_count"] * 50, "RoboCasa 流身份或分母不一致")
        row, binding, cases = RoboCasaLedger._row(db, sid)
        expected_binding = {"schema": "robocasa-ledger-binding.v1", "execution_id": value["id"], "seed": seed,
            "contract_sha256": contract["sha256"], "model_sha256": value["model_binding"]["identity_sha256"],
            "runtime_sha256": value["runtime_sha256"], "cases_sha256": digest(expected_cases),
            "contract": {k: v for k, v in contract.items() if k != "cases"}}
        _require(binding == expected_binding and cases == expected_cases, "RoboCasa 台账绑定或顺序案例不一致")
        by_case, sequence, epoch, cursor, status, active, nonces = defaultdict(list), 0, 0, 0, "ready", None, set()
        for index in db.execute("SELECT attempt_id FROM robocasa_attempts WHERE stream_id=? ORDER BY begin_sequence", (sid,)):
            attempt = RoboCasaLedger._attempt(db, sid, index["attempt_id"])
            token = _token(attempt["token"])
            _require(cursor < len(cases) and token["case_index"] == cursor and token["case_id"] == cases[cursor]["case_id"]
                     and token["epoch"] == epoch + 1 and token["nonce"] not in nonces
                     and attempt["begin_request"] == {"owner_id": token["owner_id"], "expected_sequence": sequence}
                     and type(attempt["begin_sequence"]) is int and attempt["begin_sequence"] == sequence + 1
                     and type(attempt["begin_request"]["expected_sequence"]) is int and active is None,
                     "RoboCasa 尝试token、游标或开始顺序不一致")
            nonces.add(token["nonce"])
            sequence, epoch = sequence + 1, epoch + 1
            _metadata(attempt["metadata"])
            _references(attempt["references"])
            outcome, steps = attempt["outcome"], attempt["steps"]
            if attempt["status"] == "running":
                _require(attempt["completed"] is False and outcome is None and steps is None
                         and attempt["success"] is None and attempt["final_sequence"] is None,
                         "RoboCasa 未结束尝试包含结果")
                status, active = "running", token["attempt_id"]
            else:
                _require(type(attempt["final_sequence"]) is int and attempt["final_sequence"] == sequence + 1, "RoboCasa 完成顺序不一致")
                sequence += 1
                complete = outcome in {"success", "task_failure"}
                _require(attempt["status"] == ("completed" if complete else "interrupted")
                         and attempt["completed"] is complete and attempt["success"] is (outcome == "success"),
                         "RoboCasa 结果状态与计分资格不一致")
                if outcome == "interrupted":
                    _require(steps is None and isinstance(attempt["metadata"].get("reason"), str) and bool(attempt["metadata"]["reason"]), "RoboCasa 恢复中断证据不一致")
                    epoch += 1
                else:
                    horizon = cases[cursor]["max_steps"]
                    _require(outcome in {"success", "task_failure", "cancelled", "error", "budget_exhausted"}
                             and type(steps) is int and 0 <= steps <= horizon
                             and (outcome != "success" or steps > 0)
                             and (outcome != "task_failure" or steps == horizon), "RoboCasa 结果或正常horizon失败无效")
                if complete:
                    cursor += 1
                status = ("completed" if cursor == len(cases) else "ready") if complete else "interrupted"
            history = by_case[token["case_id"]]
            history.append({**attempt, "ordinal": len(history) + 1, "run_id": token["owner_id"],
                            "run_deleted": False, "run_record_available": False})
        _require({key: row[key] for key in ("cursor", "sequence", "epoch", "status", "active_attempt")} ==
                 {"cursor": cursor, "sequence": sequence, "epoch": epoch, "status": status, "active_attempt": active},
                 "RoboCasa 最终游标、epoch或状态与全部尝试不一致")
        histories[sid], states[sid] = by_case, dict(row)
        runs[sid] = [dict(item) for item in db.execute("SELECT * FROM robocasa_stream_runs WHERE stream_id=? ORDER BY rowid", (sid,))]
        run_index = {item["run_id"]: item for item in runs[sid]}
        for history in by_case.values():
            for attempt in history:
                run = run_index.get(attempt["owner_id"])
                if run:
                    _require(run["execution_id"] == value["id"], "RoboCasa 尝试运行归属不一致")
                    attempt["run_deleted"] = bool(run["run_deleted"])
                    attempt["run_record_available"] = db.execute("SELECT 1 FROM runs WHERE id=?", (run["run_id"],)).fetchone() is not None
    return histories, states, runs


def execution(row, db, case_sink=None):
    from local_platform.evaluation.comparison.service import _pick, _CaseConditions, _AxisValues, _CaseSinkError, DENOMINATORS, STATUSES, CONDITION_AXES
    value, plan, contract, configs, streams, runtime = frozen(row, db)
    histories, states, runs = ledger_evidence(value, contract, streams, db)
    conditions = {"source_kind": SOURCE, "protocol": plan["protocol"], "classification": plan["classification"],
        "comparison_scope": "native_ordered_seed_streams", "capture": value["capture"],
        "denominators": {key: plan[key] for key in DENOMINATORS}, "plan_sha256": plan["sha256"],
        "case_set_sha256": plan["case_set_sha256"], "planner_sha256": None,
        "runtime_identity_sha256": value["runtime_sha256"], "runtime_binding_sha256": None, "native_reference_denominator": value["official_denominator"],
        "implementation_sha256": None, "reference_seed": None, "reference_pipeline_conformance": "NOT_VERIFIED",
        "native_order": {key: contract[key] for key in ("task_order", "eval_seeds", "order", "numpy_seed_scope", "model_rng_scope")}}
    context = frozen_context(value, plan)
    if context is not None:
        conditions["benchmark_context"] = comparison_context(context)
    hashes, axes = _CaseConditions(conditions), {key: _AxisValues() for key in CONDITION_AXES}
    counts, cases, successes, groups = dict.fromkeys((*STATUSES, "BLOCKED", "READY"), 0), [], 0, {"suites": {}, "tasks": {}}
    issues = ["RoboCasa 参考管线一致性尚未验证（NOT_VERIFIED）", "报告核对冻结引用和全部尝试元数据；未重新验证每步轨迹或图像附件字节"]
    if context is not None:
        issues.extend(context["comparability"]["reasons"])
    positions = {case["case_id"]: i for seed in streams for i, case in enumerate(c for c in contract["cases"] if c["eval_seed"] == seed)}
    for index, case in enumerate(plan["cases"]):
        sid = streams[case["eval_seed"]]["stream_id"]
        history = histories[sid].get(case["case_id"], [])
        latest = history[-1] if history else None
        completed = bool(latest and latest["completed"])
        status = ("succeeded" if completed else "running" if latest and latest["status"] == "running" else
                  "cancelled" if latest and latest["outcome"] == "cancelled" else "failed" if latest else "READY")
        actual = {"stream_case_index": positions[case["case_id"]], "attempt_id": latest["attempt_id"],
                  "metadata": latest["metadata"], "references": latest["references"]} if completed else None
        case_conditions = {"case": deepcopy(case), "configuration": deepcopy(configs[case["configuration_id"]]),
            "seed_binding": {"kind": "ordered_native_reset_stream", "eval_seed": case["eval_seed"],
                "stream_case_index": positions[case["case_id"]], "slot_index": case["episode_index"]},
            "actual": actual, "native_runtime": {**{key: runtime[key] for key in ("sha256", "identity_scope", "platform_source_sha256")},
                "task_identity": runtime["identities"][case["task_id"]]}}
        result = {"source_kind": SOURCE, "execution_status": "completed", "success": latest["success"],
            "native_outcome": latest["outcome"], "counted_by_native_ledger": True,
            "episodes": [{"success": latest["success"], "steps": latest["steps"], "termination": latest["outcome"]}],
            "actual_conditions": actual} if completed else None
        public_case = {**deepcopy(case), "source_kind": SOURCE, "stream_id": sid, "status": status,
            "metadata_status": case["status"], "metadata_blockers": case["blockers"], "blockers": [],
            "conditions": case_conditions, "condition_issues": issues + ([] if completed else ["此案例尚未正常完成，保留原始分母"]),
            "attempts": history, "result": result, "error": latest["outcome"] if latest and not completed else None,
            "run_id": latest["owner_id"] if latest else None, "run_deleted": latest["run_deleted"] if latest else False,
            "run_record_available": latest["run_record_available"] if latest else False}
        hashes.add(case_conditions)
        for axis, accumulator in axes.items():
            item = case_conditions
            for key in axis.split("."):
                item = item.get(key) if isinstance(item, dict) else None
            accumulator.add(item)
        counts[status] += 1
        success = int(bool(completed and latest["success"]))
        successes += success
        for name, group_id in (("suites", case["groups"]["task_group"]), ("tasks", case["task_id"])):
            group = groups[name].setdefault(group_id, {"counts": dict.fromkeys(counts, 0), "successes": 0})
            group["counts"][status] += 1
            group["successes"] += success
        if case_sink is None:
            cases.append(public_case)
        else:
            try:
                case_sink(value["id"], index, public_case)
            except Exception as exc:
                raise _CaseSinkError() from exc
    conditions["cases"], conditions_sha = hashes.finish()
    denominator = plan["effective_case_denominator"]
    def progress(counts, success, size):
        return {"completed_cases": counts["succeeded"], "finished_cases": sum(counts[k] for k in ("succeeded", "failed", "cancelled")),
                "successes": success, "denominator": size, "coverage": counts["succeeded"] / size,
                "success_rate": success / size if counts["succeeded"] == size else None}
    summary = {**_pick(value, ("id", "created_at", "plan_id", "plan_name", "model_id", "model_name", "capture")),
        **_pick(conditions, ("source_kind", "protocol", "classification", "comparison_scope", "denominators", "plan_sha256", "case_set_sha256",
                            "planner_sha256", "implementation_sha256", "reference_seed", "reference_pipeline_conformance", "native_order", "native_reference_denominator")),
        "benchmark_context": context,
        "binding_sha256": row["sha256"], "started": bool(any(runs.values()) or any(histories.values())),
        "model_identity": _pick(value["model_binding"], ("model_id", "identity_sha256", "qualification_sha256")),
        "runtime_identity": {"sha256": value["runtime_sha256"], "binding_sha256": None},
        "conditions_sha256": conditions_sha, "conditions_complete": False, "condition_issues": issues,
        "results_complete": counts["succeeded"] == denominator, "counts": counts,
        "task_failures": counts["succeeded"] - successes, "progress": progress(counts, successes, denominator),
        "official_benchmark_score": False, "official_score_available": False, "stream_runs": runs,
        "streams": list(streams.values()), "interrupted_attempts": sum(a["status"] == "interrupted" for h in histories.values() for history in h.values() for a in history),
        "group_summaries": {name: [dict(id=key, counts=g["counts"], task_failures=g["counts"]["succeeded"]-g["successes"],
            progress=progress(g["counts"], g["successes"], sum(g["counts"].values()))) for key,g in entries.items()] for name,entries in groups.items()},
        **({"cases": cases} if case_sink is None else {"case_count": denominator})}
    return summary, conditions, {key: acc.finish() for key, acc in axes.items()}
