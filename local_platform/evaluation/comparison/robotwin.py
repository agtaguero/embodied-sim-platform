"""Read-only adapter from native candidate streams to existing comparison cases.

The admission ledger owns scoring: rejected candidates never consume a requested
slot; rollout errors after a returned action do. This adapter does not replay or
change execution, and never grants reference-pipeline conformance.
"""
from collections import defaultdict
from copy import deepcopy
import json

from local_platform.evaluation_protocols import digest
from local_platform.benchmarks.context import comparison_context, frozen_context
from local_platform.robotwin_execution.ledger import RoboTwinAdmissionLedger
from local_platform.robotwin_execution.service import read_file

SOURCE = "robotwin_native"


def frozen(row):
    from local_platform.evaluation.comparison.service import _require, _check_digest, DENOMINATORS, CASE_IDENTITY
    value = json.loads(row["document"])
    _require(digest(value) == row["sha256"] and value["id"] == row["id"]
             and value["created_at"] == row["created_at"], "双臂冻结定义摘要或索引不匹配")
    read_file(value["model_reference"]["path"], expected=value["model_reference"]["sha256"])
    ref = value["plan_reference"]
    plan = read_file(ref["path"], expected=ref["sha256"])
    _check_digest(plan, "双臂冻结计划")
    _require(plan["sha256"] == value["plan_sha256"] and plan["protocol"]["sha256"] == value["protocol_sha256"]
             and plan["protocol"]["id"] == value["protocol_id"] == "robotwin-easy-hard.v2", "双臂冻结计划身份不匹配")
    _require(all(type(plan[key]) is int and plan[key] > 0 for key in DENOMINATORS), "双臂计划分母无效")
    configs = {item["id"]: item for item in plan["configurations"]}
    _require(len(configs) == plan["selected_configurations"] == len(plan["configurations"]), "双臂配置集合不一致")
    for config in configs.values():
        _check_digest(config, "双臂配置")
    dimensions, ids = set(), []
    for case in plan["cases"]:
        config = configs[case["configuration_id"]]
        _require(case["case_id"] == "case-" + digest({key: case[key] for key in CASE_IDENTITY})
                 and case["protocol_sha256"] == value["protocol_sha256"]
                 and case["configuration_sha256"] == config["sha256"] and case["task_id"] == config["task_id"]
                 and case["groups"] == config["groups"] and case["scenario"]["slot_index"] == case["episode_index"],
                 "双臂槽位案例身份不匹配")
        dimensions.add((case["configuration_id"], case["eval_seed"], case["episode_index"]))
        ids.append(case["case_id"])
    expected = {(c["id"], seed, index) for c in configs.values() for seed in c["eval_seeds"] for index in range(c["episodes"])}
    _require(dimensions == expected and len(ids) == len(set(ids)) == len(dimensions)
             and digest(ids) == plan["case_set_sha256"]
             and len(ids) == plan["effective_case_denominator"] == plan["requested_cases"] == value["requested_cases"],
             "双臂原始槽位集合或分母不一致")
    streams = {(item["configuration_id"], item["eval_seed"]): item for item in value["streams"]}
    _require(len(streams) == len(value["streams"]) and set(streams) == {(c["id"], seed) for c in configs.values() for seed in c["eval_seeds"]}
             and value["official_denominator"] == 100 * len(streams), "双臂流集合或官方分母不一致")
    return value, plan, configs, streams


def execution(row, db, case_sink=None):
    from local_platform.evaluation.comparison.service import _require, _pick, _CaseConditions, _AxisValues, _CaseSinkError, DENOMINATORS, STATUSES, CONDITION_AXES
    value, plan, configs, streams = frozen(row)
    states, histories, slots, runtimes, stream_runs = {}, {}, {}, {}, {}
    rejected = 0
    counted_errors = 0
    for dimension, stream in streams.items():
        sid = stream["stream_id"]
        config = configs[stream["configuration_id"]]
        _require(sid == "rwa-" + digest([value["id"], *dimension]) and stream["requested_slots"] == config["episodes"]
                 and stream["configuration_sha256"] == config["sha256"], "双臂流身份不匹配")
        state = RoboTwinAdmissionLedger._state(db, sid)
        binding = state["binding"]
        for key, expected in {"execution_id": value["id"], "configuration_id": dimension[0], "eval_seed": dimension[1],
                "protocol_sha256": value["protocol_sha256"], "configuration_sha256": config["sha256"],
                "model_sha256": value["model_binding"]["identity_sha256"], "runtime_sha256": stream["runtime_sha256"],
                "slots": 100, "max_steps": config["max_steps"]}.items():
            _require(binding[key] == expected, "双臂台账绑定不同：" + key)
        runtime = read_file(stream["runtime_reference"]["path"], expected=stream["runtime_reference"]["sha256"])
        _require(digest(runtime) == stream["runtime_sha256"], "双臂冻结原生身份摘要不匹配")
        runtimes[sid] = runtime
        states[sid] = state
        by_slot = defaultdict(list)
        for attempt in db.execute("SELECT * FROM robotwin_admission_attempts WHERE stream_id=? ORDER BY candidate_seed,attempt", (sid,)):
            attempt = dict(attempt)
            _require(0 <= attempt["slot_index"] < stream["requested_slots"], "候选越过请求槽位范围")
            token = {key: attempt[key] for key in ("stream_id", "candidate_seed", "attempt", "slot_index", "run_id")}
            begin_rows = db.execute("SELECT * FROM robotwin_admission_events WHERE stream_id=? AND kind='candidate_started' AND json_extract(document,'$.token.candidate_seed')=? AND json_extract(document,'$.token.attempt')=?", (sid, attempt["candidate_seed"], attempt["attempt"])).fetchall()
            _require(len(begin_rows) == 1, "候选开始证据缺失或重复")
            begin = RoboTwinAdmissionLedger._event_document(begin_rows[0])
            _require(begin["token"] == token, "候选开始证据与台账不一致")
            stage_rows = db.execute("SELECT * FROM robotwin_admission_events WHERE stream_id=? AND sequence>? AND sequence<=? AND kind='stage_completed' ORDER BY sequence LIMIT 6",
                (sid, begin_rows[0]["sequence"], attempt["final_sequence"] or state["sequence"])).fetchall()
            stages = [RoboTwinAdmissionLedger._event_document(item) for item in stage_rows]
            from local_platform.robotwin_execution.ledger import STAGES
            _require(len(stages) <= 5 and all(item["token"] == token and item["stage"] == STAGES[i + 1] for i, item in enumerate(stages)),
                     "候选阶段证据与顺序不一致")
            _require(attempt["stage"] == STAGES[len(stages)], "候选当前阶段与证据不一致")
            events = [begin, *stages]
            if attempt["final_sequence"] is not None:
                final_row = db.execute("SELECT * FROM robotwin_admission_events WHERE stream_id=? AND sequence=?", (sid, attempt["final_sequence"])).fetchone()
                final = RoboTwinAdmissionLedger._event_document(final_row)
                if final_row["kind"] == "candidate_finished":
                    _require(final["token"] == token, "候选完成证据与台账不一致")
                    _require(final["outcome"] == attempt["outcome"] and final["returned_actions"] == attempt["returned_actions"]
                             and final["success"] is bool(attempt["success"])
                             and final["counted"] == (attempt["status"] == "counted"), "候选结果与台账不一致")
                else:
                    _require(final_row["kind"] == "administrative_stop" and attempt["status"] == "interrupted"
                             and final["candidate_seed"] == token["candidate_seed"] and final["attempt"] == token["attempt"]
                             and final["reason"] == attempt["outcome"], "候选中断证据不匹配")
                events.append(final)
            else:
                _require(attempt["status"] == "running", "候选缺少完成证据")
            attempt.update(ordinal=len(by_slot[attempt["slot_index"]]) + 1, events=events,
                           candidate_status=attempt["status"], run_record_available=False, run_deleted=False)
            by_slot[attempt["slot_index"]].append(attempt)
            rejected += int(attempt["status"] == "rejected")
        histories[sid] = by_slot
        scored = [dict(item) for item in db.execute("SELECT * FROM robotwin_admission_slots WHERE stream_id=? ORDER BY slot_index", (sid,))]
        _require([item["slot_index"] for item in scored] == list(range(state["next_slot"]))
                 and len(scored) <= stream["requested_slots"], "双臂计分槽位不连续或超过请求分母")
        counted_errors += sum(slot["outcome"] == "rollout_error" for slot in scored)
        for slot in scored:
            history = by_slot[slot["slot_index"]]
            _require(bool(history), "计分槽位没有候选历史")
            final = history[-1]
            _require(final["status"] == "counted" and all(slot[key] == final[key] for key in
                ("candidate_seed", "attempt", "success", "returned_actions", "outcome", "final_sequence")), "计分槽位与候选最终结果不一致")
        _require(sum(a["status"] == "counted" for history in by_slot.values() for a in history) == len(scored), "已计分候选缺少槽位")
        slots[sid] = {item["slot_index"]: item for item in scored}
        stream_runs[sid] = [dict(item) for item in db.execute("SELECT * FROM robotwin_stream_runs WHERE stream_id=? ORDER BY rowid", (sid,))]
    conditions = {"source_kind": SOURCE, "protocol": plan["protocol"], "classification": plan["classification"],
        "comparison_scope": "native_candidate_admitted_slots", "capture": value["capture"],
        "denominators": {key: plan[key] for key in DENOMINATORS}, "plan_sha256": plan["sha256"],
        "case_set_sha256": plan["case_set_sha256"], "planner_sha256": None,
        "runtime_identity_sha256": digest({sid: stream["runtime_sha256"] for sid, stream in
            ((s["configuration_id"] + ":" + str(s["eval_seed"]), s) for s in streams.values())}),
        "runtime_binding_sha256": None, "implementation_sha256": None, "reference_seed": None,
        "reference_pipeline_conformance": "NOT_VERIFIED"}
    context = frozen_context(value, plan)
    if context is not None:
        conditions["benchmark_context"] = comparison_context(context)
    hashes = _CaseConditions(conditions)
    axes = {key: _AxisValues() for key in CONDITION_AXES}
    counts, cases, successes, groups = dict.fromkeys((*STATUSES, "BLOCKED", "READY"), 0), [], 0, {"suites": {}, "tasks": {}}
    issues = ["RoboTwin 参考管线一致性尚未验证（NOT_VERIFIED）", "候选账本证据保留；本报告未重新验证轨迹附件字节"]
    if context is not None:
        issues.extend(context["comparability"]["reasons"])
    for index, case in enumerate(plan["cases"]):
        config = configs[case["configuration_id"]]
        stream = streams[(config["id"], case["eval_seed"])]
        sid, slot_index = stream["stream_id"], case["scenario"]["slot_index"]
        history, slot, state = histories[sid].get(slot_index, []), slots[sid].get(slot_index), states[sid]
        latest = history[-1] if history else None
        status = ("succeeded" if slot else "running" if latest and latest["status"] == "running" else
                  "cancelled" if latest and latest["outcome"] == "cancelled" else "failed" if latest and latest["status"] == "interrupted" else
                  "BLOCKED" if state["halt_reason"] in {"zero_action_limit", "seed_exhausted"} else "READY")
        actual = {"candidate_seed": slot["candidate_seed"], "candidate_attempt": slot["attempt"],
                  "runtime_identity_sha256": stream["runtime_sha256"],
                  "native_initialization": [{"metadata": event.get("metadata"),
                      "references": [{key: ref[key] for key in ("sha256", "size_bytes")} for ref in event.get("references", [])]}
                      for event in latest["events"] if event.get("stage") == "evaluation_ready"]} if slot else None
        case_conditions = {"case": deepcopy(case), "configuration": deepcopy(config),
            "seed_binding": {"kind": "candidate_admission", "eval_seed": case["eval_seed"],
                             "candidate_seed_start": state["binding"]["candidate_seed_start"], "slot_index": slot_index},
            "actual": actual, "native_runtime": runtimes[sid]}
        result = {"source_kind": SOURCE, "execution_status": "completed", "success": bool(slot["success"]),
                  "native_outcome": slot["outcome"], "counted_by_native_ledger": True,
                  "episodes": [{"success": bool(slot["success"]), "steps": slot["returned_actions"], "termination": slot["outcome"]}],
                  "actual_conditions": actual} if slot else None
        case_issues = list(issues) + ([] if slot else ["请求槽位尚无计分结果，仍保留原始分母"])
        public_case = {**deepcopy(case), "source_kind": SOURCE, "stream_id": sid, "status": status,
            "metadata_status": case["status"], "metadata_blockers": case["blockers"], "blockers": [],
            "conditions": case_conditions, "condition_issues": case_issues, "attempts": history,
            "result": result, "error": state["halt_reason"] if not slot else None,
            "run_id": None, "run_deleted": False, "run_record_available": False}
        hashes.add(case_conditions)
        for axis, accumulator in axes.items():
            val = case_conditions
            for key in axis.split("."):
                val = val.get(key) if isinstance(val, dict) else None
            accumulator.add(val)
        counts[status] += 1
        success = int(bool(slot and slot["success"]))
        successes += success
        for name, group_id in (("suites", case["groups"].get("difficulty", "ungrouped")), ("tasks", case["task_id"])):
            group = groups[name].setdefault(group_id, {"counts": dict.fromkeys(counts, 0), "successes": 0, "counted_execution_errors": 0})
            group["counts"][status] += 1
            group["successes"] += success
            group["counted_execution_errors"] += int(bool(slot and slot["outcome"] == "rollout_error"))
        if case_sink is None:
            cases.append(public_case)
        else:
            try:
                case_sink(value["id"], index, public_case)
            except Exception as exc:
                raise _CaseSinkError() from exc
    conditions["cases"], conditions_sha = hashes.finish()
    denominator = plan["effective_case_denominator"]
    complete = counts["succeeded"] == denominator
    def progress(counts, success, size):
        return {"completed_cases": counts["succeeded"], "finished_cases": sum(counts[k] for k in ("succeeded", "failed", "cancelled")),
                "successes": success, "denominator": size, "coverage": counts["succeeded"] / size,
                "success_rate": success / size if counts["succeeded"] == size else None}
    summary = {**_pick(value, ("id", "created_at", "plan_id", "plan_name", "model_id", "model_name", "capture")),
        **_pick(conditions, ("source_kind", "protocol", "classification", "comparison_scope", "denominators", "plan_sha256",
                          "case_set_sha256", "planner_sha256", "implementation_sha256", "reference_seed", "reference_pipeline_conformance")),
        "benchmark_context": context,
        "binding_sha256": row["sha256"], "started": any(stream_runs.values()) or any(histories.values()),
        "model_identity": _pick(value["model_binding"], ("model_id", "identity_sha256", "qualification_sha256")),
        "runtime_identity": {"sha256": conditions["runtime_identity_sha256"], "binding_sha256": None},
        "conditions_sha256": conditions_sha, "conditions_complete": False, "condition_issues": issues,
        "results_complete": complete, "counts": counts, "task_failures": counts["succeeded"] - successes - counted_errors, "counted_execution_errors": counted_errors,
        "progress": progress(counts, successes, denominator), "rejected_candidates": rejected,
        "official_benchmark_score": False, "official_score_available": False,
        "stream_runs": stream_runs, "group_summaries": {name: [dict(id=key, counts=g["counts"], task_failures=g["counts"]["succeeded"]-g["successes"]-g["counted_execution_errors"], counted_execution_errors=g["counted_execution_errors"],
            progress=progress(g["counts"], g["successes"], sum(g["counts"].values()))) for key,g in entries.items()] for name,entries in groups.items()},
        **({"cases": cases} if case_sink is None else {"case_count": denominator})}
    return summary, conditions, {axis: acc.finish() for axis, acc in axes.items()}
