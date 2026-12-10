"""Index same-task, same-condition episodes inside an immutable comparison snapshot."""
from local_platform.evaluation_protocols import digest


def index_case(db, execution_id, ordinal, case):
    conditions = case["conditions"]
    # A missing observation of the initial state cannot establish a match, even when both slots are empty.
    slot = (case["task_id"], case["eval_seed"], case["episode_index"])
    key = digest([*slot, conditions]) if conditions.get("actual") and not case["condition_issues"] else f"{execution_id}:{ordinal}"
    db.execute("INSERT INTO episodes VALUES(?,?,?,?,?,?)",
               (*slot, key, execution_id, ordinal))


def finish_index(db, executions):
    for execution in executions:
        runtime = execution["runtime_identity"]
        context = (execution["source_kind"], execution["protocol"]["sha256"], runtime["sha256"])
        if not runtime.get("inputs_complete", execution["conditions_complete"]):
            context += (execution["id"],)
        db.execute("UPDATE episodes SET match_key=? || match_key WHERE execution_id=?",
                   (digest(context), execution["id"]))
    # Multiple checkpoint variants can occupy the same physical slot in one execution.
    # Never pick one arbitrarily for another model's column.
    db.execute("""CREATE TEMP TABLE ambiguous AS SELECT DISTINCT match_key FROM episodes
                  GROUP BY execution_id, task, seed, episode, match_key HAVING count(*) > 1""")
    db.execute("""UPDATE episodes SET match_key=execution_id || ':' || ordinal
                  WHERE match_key IN (SELECT match_key FROM ambiguous)""")
    db.execute("CREATE INDEX task_episodes ON episodes(task,seed,episode,match_key)")


def page(db, reader, task, offset, limit):
    groups = "FROM episodes WHERE task=? GROUP BY seed,episode,match_key"
    total = db.execute(f"SELECT count(*) FROM (SELECT 1 {groups})", (task,)).fetchone()[0]
    rows = db.execute(f"SELECT seed,episode,match_key {groups} ORDER BY seed,episode,match_key LIMIT ? OFFSET ?",
                      (task, limit, offset)).fetchall()
    items = []
    for seed, index, key in rows:
        cases = {}
        refs = db.execute("""SELECT e.execution_id,c.node_sha256 FROM episodes e
            JOIN cases c USING(execution_id,ordinal) WHERE e.task=? AND e.seed=? AND e.episode=? AND e.match_key=?""",
                          (task, seed, index, key))
        for execution_id, ref in refs:
            case = reader.decode(ref)
            if (case["task_id"], case["eval_seed"], case["episode_index"]) != (task, seed, index) or execution_id in cases:
                raise ValueError("回合索引与快照案例不一致")
            result = case.get("result") or {}
            cases[execution_id] = {k: case.get(k) for k in ("case_id", "configuration_id", "status", "run_deleted")}
            actual = case["conditions"].get("actual") or {}
            cases[execution_id].update(success=result.get("success"), videos=result.get("videos", {}),
                actual={k: actual[k] for k in ("native_reset_sha256", "initial_state_sha256", "reference_state_sha256",
                    "layout_sha256", "native_episode_seed", "native_episode_id", "seed") if k in actual},
                native_outcome=result.get("native_outcome"))
        items.append({"key": key, "eval_seed": seed, "episode_index": index, "cases": cases})
    return {"task_id": task, "total": total, "offset": offset, "limit": limit, "items": items}
