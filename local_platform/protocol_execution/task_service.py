"""One owned LIBERO task process with durable per-case accounting.

The controller owns execution and policy lifetime; child runs only hold case
attempts. Completed prefixes are replay inputs, never new scored attempts.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import time

from fastapi import HTTPException

from ..evaluation_protocols import digest
from ..model_control import atomic_json, bounded_json, now
from ..protocol_plans.service import encoded
from .bindings import ROOT, implementation_identity
from .capture import capture_mode

BENCHMARK_PROFILE = "libero-benchmark-default.v1"
TERMINAL = {"succeeded", "failed", "cancelled"}
REQUEST_SCHEMA = "libero-protocol-task-execution-request.v1"
_RUN_ID = re.compile(r"[0-9a-f]{16}")


def _require(condition, message):
    if not condition:
        raise HTTPException(409, message)


def initialize(service):
    """Retain task outcomes independently of deletable driver run rows."""
    with service.store.lock, service.store.db:
        service.store.db.executescript("""
            CREATE TABLE IF NOT EXISTS protocol_task_attempts (
                execution_id TEXT NOT NULL REFERENCES protocol_executions(id),
                group_case_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                run_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL, error TEXT,
                run_deleted INTEGER NOT NULL DEFAULT 0 CHECK(run_deleted IN (0,1)),
                PRIMARY KEY(execution_id, group_case_id, ordinal));
            DROP TRIGGER IF EXISTS protocol_task_attempt_update;
            CREATE TRIGGER protocol_task_attempt_update AFTER UPDATE ON runs
            WHEN json_extract(NEW.payload,'$.protocol_task_controller')=1
            BEGIN
                UPDATE protocol_task_attempts SET status=CASE WHEN NEW.status='succeeded' THEN 'running' ELSE NEW.status END,
                    error=json_extract(NEW.payload,'$.error') WHERE run_id=NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS protocol_task_attempt_delete AFTER DELETE ON runs
            WHEN json_extract(OLD.payload,'$.protocol_task_controller')=1
            BEGIN
                UPDATE protocol_task_attempts SET run_deleted=1 WHERE run_id=OLD.id;
            END;
        """)


def _owned_controllers(service):
    owned = set()
    for name in ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup"):
        owned.update(getattr(service.manager, name, {}))
    return owned


def controller_rows(db, execution_id):
    """Read-only projection for report snapshots, including older databases."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='protocol_task_attempts'").fetchone():
        return []
    rows = db.execute("""SELECT a.* FROM protocol_task_attempts a
        WHERE execution_id=? AND ordinal=(SELECT MAX(b.ordinal) FROM protocol_task_attempts b
            WHERE b.execution_id=a.execution_id AND b.group_case_id=a.group_case_id)
        ORDER BY group_case_id""", (execution_id,)).fetchall()
    return [dict(row) | {"run_deleted": bool(row["run_deleted"])} for row in rows]


def controller_summary(service, execution_id):
    """Read latest task attempts; failed/deleted drivers still prevent completion."""
    with service.manager.proc_lock, service.store.lock:
        controllers = controller_rows(service.store.db, execution_id)
        all_ids = {row[0] for row in service.store.db.execute(
            "SELECT run_id FROM protocol_task_attempts WHERE execution_id=?", (execution_id,))}
        cleanup = sorted(all_ids & _owned_controllers(service))
    counts = {status: sum(row["status"] == status for row in controllers)
              for status in ("queued", "running", "succeeded", "failed", "cancelled")}
    errors = [{key: row[key] for key in ("group_case_id", "run_id", "status", "error", "run_deleted")}
              for row in controllers if row["status"] in {"failed", "cancelled"}]
    return {"controllers": controllers, "counts": counts, "errors": errors,
            "complete": bool(controllers) and counts["succeeded"] == len(controllers) and not cleanup,
            "active": bool(counts["queued"] or counts["running"] or cleanup), "cleanup_pending": cleanup}


def record_controller_failure(service, run_id, error):
    """An outer policy-session failure can occur after the run terminal barrier."""
    message = str(getattr(error, "detail", error))[:2000]
    with service.store.lock:
        row = service.store.db.execute("SELECT 1 FROM protocol_task_attempts WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return
        try:
            service.store.update(run_id, status="failed", finished_at=now(), error=message)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        with service.store.db:
            service.store.db.execute("UPDATE protocol_task_attempts SET status='failed',error=? WHERE run_id=?",
                                     (message, run_id))


def record_controller_success(service, run_id):
    """Acknowledge completion only after native/policy cleanup and lease release."""
    with service.store.lock, service.store.db:
        service.store.db.execute("""UPDATE protocol_task_attempts SET status='succeeded',error=NULL
            WHERE run_id=? AND status='running' AND EXISTS (
                SELECT 1 FROM runs WHERE id=? AND status='succeeded')""", (run_id, run_id))


def recover_controllers(service):
    """Startup only, after ownership acquisition and Store recovery.

    A terminal run without its post-cleanup acknowledgement does not prove task
    completion. Preserve the case results and allow prefix reconstruction.
    """
    with service.store.lock, service.store.db:
        service.store.db.execute("""UPDATE protocol_task_attempts SET status='failed',
            error='控制服务重启时任务成功确认尚未完成；保留案例结果，可恢复校验前缀'
            WHERE status IN ('queued','running')""")


def _groups(value):
    plan = value["plan"]
    _require(plan["protocol"]["id"] == BENCHMARK_PROFILE, "任务顺序流需要 LIBERO benchmark 档案")
    configs = {item["id"]: item for item in plan["configurations"]}
    groups = {}
    for case in plan["cases"]:
        config = configs[case["configuration_id"]]
        _require((config["max_steps"] == 600 or (plan["classification"] == "custom"
                 and type(config["max_steps"]) is int and config["max_steps"] > 0)) and config["warmup_steps"] == 5
                 and config["warmup_action"] == [0.] * 7,
                 "任务顺序流必须保留 600 步及 5 次零动作等待")
        groups.setdefault((case["configuration_id"], case["eval_seed"]), []).append(case)
    for group in groups.values():
        _require([case["episode_index"] for case in group] == list(range(len(group))),
                 "任务案例必须按冻结初态顺序组成完整前缀")
    return groups


def _latest(service, execution_id):
    with service.store.lock:
        rows = service.store.db.execute(
            "SELECT * FROM protocol_case_attempts WHERE execution_id=? ORDER BY ordinal", (execution_id,)).fetchall()
    result = {}
    for row in rows:
        result[row["case_id"]] = dict(row)
    return result


def _run(service, run_id):
    _require(isinstance(run_id, str) and _RUN_ID.fullmatch(run_id), "任务运行标识无效")
    try:
        return service.store.get(run_id, private=True)
    except HTTPException as exc:
        raise HTTPException(409, "任务运行记录已缺失，不能重建执行") from exc


def _directory(service, run_id):
    _require(isinstance(run_id, str) and _RUN_ID.fullmatch(run_id), "任务产物运行标识无效")
    root = service.manager.directory / "runs"
    path = root / run_id
    _require(not root.is_symlink() and not path.is_symlink()
             and path.resolve().parent == root.resolve(), "任务产物路径无效")
    return path


def _check_case_run(service, value, case, run):
    expected = service._new_run(value, case)
    fields = ("source_kind", "protocol_execution_id", "protocol_plan_id", "protocol_case_id",
              "benchmark_id", "task_id", "backend_id", "model_id", "purpose", "policy_id",
              "seed", "init_state_index", "max_steps", "capture_mode", "execution_binding")
    _require(all(run.get(key) == expected[key] for key in fields), "任务子运行条件与冻结案例不一致")
    protocol = run["execution_binding"]["policy"]["protocol"]
    _require(protocol.get("native_camera_size") == 128 and protocol.get("policy_lifecycle") == "task_session",
             "任务顺序流必须使用 128 像素观测及任务级策略会话")


def _prefix_result(service, value, case, run_id, latest, expected_digest=None):
    prior = latest.get(case["case_id"])
    _require(prior is not None and prior["run_id"] == run_id and prior["status"] == "succeeded"
             and not prior["run_deleted"] and prior["result"], "任务重建只能使用未删除的已完成前缀")
    run = _run(service, run_id)
    _check_case_run(service, value, case, run)
    _require(run["status"] == "succeeded" and run.get("episodes") == 1, "重建前缀不是完成案例")
    result = json.loads(prior["result"])
    _require(result.get("execution_status") == "completed" and run.get("result") == result,
             "任务前缀运行与持久结果不一致")
    if expected_digest is not None:
        _require(digest(result) == expected_digest, "任务重建前缀结果已改变")
    directory = _directory(service, run_id)
    result_path = directory / "result.json"
    _require(not result_path.is_symlink() and result_path.is_file(), "任务前缀结果文件不可用")
    _require(bounded_json(result_path, 4 * 1024**2) == result, "任务前缀结果文件已改变")
    service.validate_result(result, run, value, directory)
    trace = directory / result["episodes"][0]["trace"]["path"]
    _require(not trace.is_symlink() and trace.is_file() and trace.resolve().parent == directory.resolve(),
             "任务前缀轨迹路径无效")
    return result, trace


def _rng_restore(service, value, group, prefix, latest):
    if not prefix:
        return None
    case = group[len(prefix) - 1]
    result, _ = _prefix_result(service, value, case, prefix[case["case_id"]], latest)
    from .rng_evidence import binding, verify
    run = _run(service, prefix[case["case_id"]])
    policy = run["execution_binding"]["policy"]
    directory = _directory(service, run["id"])
    evidence = result.get("policy_rng_state")
    verify(evidence, directory, binding({"model_identity": policy, "integration_plan": policy["integration_plan"]}), case["case_id"])
    return {"path": str((directory / evidence["path"]).resolve()), "sha256": evidence["sha256"]}


def live_controllers(service, execution_id):
    """Include terminal controllers whose process or lease is still being reaped."""
    with service.manager.proc_lock, service.store.lock:
        rows = service.store.db.execute(
            "SELECT payload FROM runs WHERE json_extract(payload,'$.protocol_execution_id')=? "
            "AND json_extract(payload,'$.protocol_task_controller')=1", (execution_id,)).fetchall()
        owned = _owned_controllers(service)
    return [run for row in rows if (run := json.loads(row[0]))["status"] not in TERMINAL or run["id"] in owned]


def finalize_controller_children(service, run_id):
    """Called after driver exit, including failures before policy startup."""
    initialize(service)
    run = _run(service, run_id)
    if run.get("protocol_task_controller") is not True:
        return
    if run["status"] not in TERMINAL:
        run = service.store.update(run_id, status="failed", finished_at=now(),
                                   error="任务控制器未正常完成；剩余案例保留待恢复")
    status = "cancelled" if run["status"] == "cancelled" else "failed"
    with service.store.lock:
        rows = service.store.db.execute(
            "SELECT id FROM runs WHERE json_extract(payload,'$.protocol_task_controller_id')=? "
            "AND json_extract(payload,'$.protocol_execution_id')=? AND status NOT IN ('succeeded','failed','cancelled')",
            (run_id, run["protocol_execution_id"])).fetchall()
    for row in rows:
        service.store.update(row[0], status=status, finished_at=now(),
                             error=run.get("error") or "任务控制器已结束，此案例尚未完成")


def cancel_controllers(service, execution_id):
    for run in live_controllers(service, execution_id):
        service.manager.cancel(run["id"])
        finalize_controller_children(service, run["id"])


def enqueue(service, value, cases, attempts):
    initialize(service)
    groups = _groups(value)
    _require(not live_controllers(service, value["id"]) and not controller_summary(service, value["id"])["active"],
             "任务控制器仍在执行或清理，不能重复派发")
    selected = {case["case_id"] for case in cases}
    canonical = {case["case_id"]: case for group in groups.values() for case in group}
    _require(len(selected) == len(cases) and selected <= canonical.keys()
             and all(case == canonical[case["case_id"]] for case in cases), "派发案例与冻结集合不一致")
    latest = _latest(service, value["id"])
    retry_groups = {row["group_case_id"] for row in controller_summary(service, value["id"])["controllers"]
                    if row["status"] in {"failed", "cancelled"}}
    _require(all((attempts.get(case_id, [{}])[-1].get("run_id"), attempts.get(case_id, [{}])[-1].get("status"))
                 == (prior["run_id"], prior["status"]) for case_id, prior in latest.items()),
             "派发前案例尝试已变化")
    controllers, children = [], []
    for group in groups.values():
        replay_only = group[0]["case_id"] in retry_groups and all(
            latest.get(case["case_id"], {}).get("status") == "succeeded" for case in group)
        if not selected.intersection(case["case_id"] for case in group) and not replay_only:
            continue
        prefix, pending, evidence = {}, [], {}
        for case in group:
            case_id = case["case_id"]
            prior = latest.get(case_id)
            if prior and prior["status"] == "succeeded":
                _require(not pending and case_id not in selected, "完成案例必须是任务连续前缀")
                result, _ = _prefix_result(service, value, case, prior["run_id"], latest)
                prefix[case_id], evidence[case_id] = prior["run_id"], digest(result)
            else:
                _require(case_id in selected and (prior is None or prior["status"] in {"failed", "cancelled"}),
                         "任务剩余案例必须完整派发，不允许空洞或仍在运行的尝试")
                _require(not service._case_reasons(value, case), "任务含不可执行案例，不能省略后继续")
                pending.append(case)
        controller = service._new_run(value, group[0])
        child_runs = [service._new_run(value, case) for case in pending]
        controller.update(protocol_task_controller=True, episodes=len(group),
                          protocol_task_children={run["protocol_case_id"]: run["id"] for run in child_runs},
                          protocol_task_prefix=prefix, protocol_task_prefix_evidence=evidence)
        if restore := _rng_restore(service, value, group, prefix, latest):
            controller["benchmark_rng_restore"] = restore
        for child in child_runs:
            child.update(protocol_task_controller_id=controller["id"], _policy_epoch=controller["_policy_epoch"])
        controllers.append(controller)
        children.extend(child_runs)
    _require(sum(len(run["protocol_task_children"]) for run in controllers) == len(selected), "任务派发未覆盖全部请求案例")
    with service.store.lock, service.store.db:
        _require(_latest(service, value["id"]) == latest, "任务派发期间案例尝试已变化")
        for run in children + controllers:
            service.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], "queued", run["created_at"], encoded(run)))
        for run in children:
            prior = latest.get(run["protocol_case_id"])
            ordinal = prior["ordinal"] + 1 if prior else 1
            service.store.db.execute(
                "INSERT INTO protocol_case_attempts(execution_id,case_id,ordinal,run_id,status,created_at) VALUES(?,?,?,?,?,?)",
                (value["id"], run["protocol_case_id"], ordinal, run["id"], "queued", run["created_at"]))
        for run in controllers:
            ordinal = service.store.db.execute(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM protocol_task_attempts WHERE execution_id=? AND group_case_id=?",
                (value["id"], run["protocol_case_id"])).fetchone()[0]
            service.store.db.execute("INSERT INTO protocol_task_attempts VALUES(?,?,?,?,?,?,0)",
                (value["id"], run["protocol_case_id"], ordinal, run["id"], "queued", None))
        service.store.db.execute("UPDATE protocol_executions SET started=1 WHERE id=?", (value["id"],))
    try:
        for run in children:
            service.store.log(run["id"], f"已排入任务顺序流，等待加载保存初态 {run['init_state_index']}。")
        for run in controllers:
            service.store.log(run["id"], "LIBERO 任务按冻结初态顺序执行；完成前缀只重建、不重复计分。")
            service.manager.queue.put(run["id"])
    except Exception:
        for run in controllers:
            finalize_controller_children(service, run["id"])
        raise
    return service.get(value["id"])


def validate_controller(service, run, value):
    """Validate ownership, frozen policy conditions, and exact durable prefix."""
    _require(run.get("protocol_task_controller") is True, "运行不是任务控制器")
    groups = _groups(value)
    group = next((group for group in groups.values() if group[0]["case_id"] == run["protocol_case_id"]), None)
    _require(group is not None and run.get("episodes") == len(group), "控制器任务范围与冻结计划不一致")
    _check_case_run(service, value, group[0], run)
    _require(isinstance(run.get("_policy_epoch"), str) and re.fullmatch(r"[0-9a-f]{32}", run["_policy_epoch"]),
             "任务策略进程身份无效")
    children, prefix, evidence = (run.get(name) for name in
        ("protocol_task_children", "protocol_task_prefix", "protocol_task_prefix_evidence"))
    _require(all(isinstance(item, dict) for item in (children, prefix, evidence)) and (children or prefix),
             "任务控制器缺少子运行或前缀映射")
    ids = [case["case_id"] for case in group]
    _require(set(prefix) == set(ids[:len(prefix)]) and set(children) == set(ids[len(prefix):])
             and set(evidence) == set(prefix) and len(set(children.values()) | set(prefix.values())) == len(group)
             and run["id"] not in set(children.values()) | set(prefix.values()), "任务前缀及子运行存在重复、空洞或越界")
    latest = _latest(service, value["id"])
    _require(run.get("benchmark_rng_restore") == _rng_restore(service, value, group, prefix, latest),
             "任务恢复的策略随机状态与已完成前缀不一致")
    with service.store.lock:
        own_attempt = service.store.db.execute("SELECT 1 FROM protocol_case_attempts WHERE run_id=?", (run["id"],)).fetchone()
        task_attempt = service.store.db.execute("SELECT * FROM protocol_task_attempts WHERE run_id=?", (run["id"],)).fetchone()
    _require(own_attempt is None, "任务控制器不能作为计分案例")
    _require(task_attempt is not None and task_attempt["execution_id"] == value["id"]
             and task_attempt["group_case_id"] == group[0]["case_id"] and task_attempt["status"] == "queued"
             and not task_attempt["run_deleted"], "任务控制器与持久尝试账本不一致")
    for case in group:
        case_id = case["case_id"]
        _require(not service._case_reasons(value, case), "任务案例准入条件不再满足")
        if case_id in prefix:
            _prefix_result(service, value, case, prefix[case_id], latest, evidence[case_id])
            continue
        child = _run(service, children[case_id])
        _check_case_run(service, value, case, child)
        _require(child.get("protocol_task_controller_id") == run["id"] and child.get("episodes") == 1
                 and child.get("protocol_task_controller") is not True and child.get("_policy_epoch") == run["_policy_epoch"]
                 and child["status"] == "queued" and latest.get(case_id, {}).get("run_id") == child["id"]
                 and latest[case_id]["status"] == "queued", "任务子运行归属、状态或策略身份不一致")
    return group


def _request(service, run, value, group, policy_config, directory):
    path, raw_sha = service._plan_path(value)
    config = bounded_json(Path(policy_config), 2 * 1024**2)
    _require(config.get("scope", {}).get("policy_epoch") == run["_policy_epoch"], "策略服务与任务控制器身份不一致")
    latest, tasks = _latest(service, value["id"]), []
    configurations = {item["id"]: item for item in value["plan"]["configurations"]}
    for case in group:
        case_id = case["case_id"]
        child_id = run["protocol_task_children"].get(case_id)
        result = trace = None
        if child_id:
            output = _directory(service, child_id)
        else:
            result, trace = _prefix_result(service, value, case, run["protocol_task_prefix"][case_id], latest,
                                           run["protocol_task_prefix_evidence"][case_id])
            output = directory / ("replay-" + case_id)
        _require(not output.is_symlink(), "任务案例输出目录不可为符号链接")
        output.mkdir(parents=True, exist_ok=True)
        policy = service.bindings.policy(value["model"], value["fixed_model"], configurations[case["configuration_id"]],
                                         case, value["plan"]["protocol"]["id"], value["request"].get("reference_seed"))
        tasks.append({"case_id": case_id, "policy_identity": policy, "output_dir": str(output.resolve()),
                      "run_id": child_id, "replay_result": result,
                      "replay_trace_path": str(trace.resolve()) if trace is not None else None})
    return {"schema_version": REQUEST_SCHEMA, "frozen_plan_path": str(path.resolve()), "frozen_plan_sha256": raw_sha,
            "source_path": value["runtime"]["source_path"], "runtime_identity": value["runtime"]["runtime_identity"],
            "reference_seed": value["request"].get("reference_seed"), "capture": value["capture"],
            "capture_mode": capture_mode(value), "max_wall_seconds": 7200, "policy_config": config,
            "output_dir": str(directory.resolve()), "tasks": tasks}


def execute_environment(service, run_id, policy_config):
    process = completion = None
    try:
        run = _run(service, run_id)
        if run["status"] != "queued" or service.manager.stop.is_set():
            return
        _require(policy_config is not None, "任务控制器缺少策略服务")
        value, _ = service._load(run["protocol_execution_id"])
        _require(implementation_identity() == value["implementation_sha256"], "排队期间任务执行实现身份变化")
        group = validate_controller(service, run, value)
        directory = _directory(service, run_id)
        directory.mkdir(parents=True, exist_ok=True)
        request = _request(service, run, value, group, policy_config, directory)
        atomic_json(directory / "request-private.json", request)
        pending = [case["case_id"] for case in group if case["case_id"] in run["protocol_task_children"]]
        completed, episodes, failed_case_id = [], [], None
        env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
                   PYTHONUNBUFFERED="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4", MUJOCO_GL="egl")
        if capture_mode(value) == "video":
            import imageio_ffmpeg
            env["SIM_PLATFORM_FFMPEG"] = imageio_ffmpeg.get_ffmpeg_exe()

        def progress():
            nonlocal failed_case_id
            path = directory / "progress.json"
            if not path.exists():
                return None
            _require(not path.is_symlink(), "任务进度文件不可为符号链接")
            state = bounded_json(path, 1024**2)
            observed = state.get("completed_case_ids")
            _require(isinstance(observed, list) and observed == pending[:len(observed)]
                     and observed[:len(completed)] == completed
                     and state.get("status") in {"running", "completed", "failed"}, "任务进度重复、倒退或跳过冻结案例")
            active, replay_active = state.get("active_case_id"), state.get("replay_active_case_id")
            if active is not None:
                _require(state["status"] == "running" and len(observed) < len(pending)
                         and active == pending[len(observed)] and replay_active is None,
                         "任务当前案例不在已完成前缀之后")
            if replay_active is not None:
                _require(state["status"] == "running" and not observed
                         and replay_active in run["protocol_task_prefix"] and active is None,
                         "任务重建进度不属于已完成前缀")
            for case_id in observed[len(completed):]:
                child_id = run["protocol_task_children"][case_id]
                child = _run(service, child_id)
                child_dir = _directory(service, child_id)
                result_path = child_dir / "result.json"
                _require(not result_path.is_symlink(), "任务子结果路径无效")
                result = bounded_json(result_path, 4 * 1024**2)
                service.validate_result(result, child, value, child_dir)
                _require(result["execution_status"] == "completed", "任务完成进度不能包含异常案例")
                with service.manager.proc_lock:
                    _require(service.store.get(run_id)["status"] == "running"
                             and service.store.get(child_id)["status"] not in TERMINAL,
                             "取消或已结束的任务不能发布迟到结果")
                    service.store.update(child_id, status="succeeded", started_at=child.get("started_at") or now(),
                                         finished_at=now(), progress=1,
                                         completed_episodes=1, result=result, error=None)
                    service.store.log(child_id, "原生回合正常结束：" + ("任务成功" if result["success"] else "任务失败") + "；结果、动作轨迹和随机状态已保存。")
                completed.append(case_id)
                episodes.extend(deepcopy(result["episodes"]))
            failed = state.get("failed_case_id")
            if failed is not None:
                _require(state["status"] == "failed" and len(observed) < len(pending)
                         and failed == pending[len(observed)] and failed_case_id in {None, failed},
                         "任务异常案例不在已完成前缀之后")
                if failed_case_id is None:
                    child_id = run["protocol_task_children"][failed]
                    child, child_dir = _run(service, child_id), _directory(service, child_id)
                    result_path = child_dir / "result.json"
                    _require(not result_path.is_symlink(), "任务异常结果路径无效")
                    result = bounded_json(result_path, 4 * 1024**2)
                    service.validate_result(result, child, value, child_dir)
                    _require(result["execution_status"] == "failed", "任务异常进度必须对应异常结果")
                    with service.manager.proc_lock:
                        _require(service.store.get(run_id)["status"] == "running"
                                 and service.store.get(child_id)["status"] not in TERMINAL,
                                 "取消或已结束的任务不能发布迟到异常结果")
                        service.store.update(child_id, status="failed", finished_at=now(), result=result,
                            error=json.dumps(result["episodes"][0].get("error") or state.get("error"), ensure_ascii=False))
                    failed_case_id = failed
            if active is not None:
                child_id = run["protocol_task_children"][active]
                with service.manager.proc_lock:
                    _require(service.store.get(run_id)["status"] == "running", "已结束的任务不能更新当前案例")
                    child = service.store.get(child_id)
                    _require(child["status"] in {"queued", "running"}, "任务当前案例已结束")
                    if child["status"] == "queued":
                        service.store.update(child_id, status="running", started_at=now())
                        service.store.log(child_id, f"开始原生回合，加载保存初态 {child['init_state_index']}，沿用当前任务环境与策略随机流。")
            return state

        with (directory / "worker.log").open("w") as log:
            with service.manager.proc_lock:
                if service.store.get(run_id)["status"] != "queued" or service.manager.stop.is_set():
                    return
                service.store.update(run_id, status="running", started_at=now())
                process = subprocess.Popen([value["runtime"]["python"], "-u", "-m", "local_platform.protocol_execution.task_worker",
                    "--request", str(directory / "request-private.json"), "--output-dir", str(directory)],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    pass_fds=getattr(service.manager, "execution_fds", lambda _id: ())(run_id))
                service.manager.processes[run_id] = process
            deadline = time.monotonic() + 7210
            while process.poll() is None:
                if service.manager.stop.is_set() or service.store.get(run_id)["status"] in TERMINAL:
                    return
                _require(time.monotonic() <= deadline, "任务执行超过墙钟预算")
                progress()
                time.sleep(.1)
            if service.store.get(run_id)["status"] in TERMINAL:
                return
            state = progress()
            _require(implementation_identity() == value["implementation_sha256"], "执行期间任务执行实现身份变化")
            success = bool(state and state["status"] == "completed" and completed == pending and process.returncode == 0)
            error = None if success else (state or {}).get("error") or "任务执行器未正常完成全部案例"
            result = {"source_kind": "protocol_cases", "execution_status": "completed" if success else "failed",
                      "success": bool(episodes) and all(episode["success"] for episode in episodes),
                      "official_benchmark_score": False, "official_score_available": False, "episodes": episodes,
                      "summary": {"episodes": len(episodes), "successes": sum(episode["success"] for episode in episodes),
                                  "requested_episodes": len(pending), "replayed_episodes": len(group) - len(pending)}}
            completion = {"status": "succeeded" if success else "failed", "finished_at": now(),
                          "progress": len(completed) / len(pending) if pending else int(success),
                          "completed_episodes": len(completed), "result": result,
                          "error": json.dumps(error, ensure_ascii=False) if error is not None else None}
    except Exception as exc:
        service.store.update(run_id, status="failed", finished_at=now(), error=str(getattr(exc, "detail", exc))[:2000])
        raise
    finally:
        try:
            if process is not None:
                service.manager.terminate(process)
                with service.manager.proc_lock:
                    service.manager.processes.pop(run_id, None)
            if completion is not None and service.store.get(run_id)["status"] not in TERMINAL:
                atomic_json(directory / "result.json", completion["result"])
                service.store.update(run_id, **completion)
        except Exception as exc:
            service.store.update(run_id, status="failed", finished_at=now(),
                                 error="任务控制器清理或结果发布失败：" + str(exc)[:1600])
            raise
        finally:
            finalize_controller_children(service, run_id)
