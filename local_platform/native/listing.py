"""Compact native execution pages. Detail and comparison still verify the original evidence."""
from collections import defaultdict
from contextlib import closing
import json
import sqlite3

from .serial_identity import serial_identity


def tables(ns):
    return f"""
        CREATE TABLE IF NOT EXISTS {ns}_list_definitions (
            id TEXT PRIMARY KEY REFERENCES {ns}_executions(id) ON DELETE CASCADE,
            plan_id TEXT NOT NULL, document TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS {ns}_listed_attempts ON {ns}_stream_runs(execution_id,stream_id,created_at DESC,run_id DESC);
        CREATE INDEX IF NOT EXISTS {ns}_listed_executions ON {ns}_executions(created_at DESC,id DESC);
        CREATE TABLE IF NOT EXISTS {ns}_list_results (
            run_id TEXT PRIMARY KEY REFERENCES {ns}_attempt_state(run_id) ON DELETE CASCADE,
            document TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS {ns}_invalidate_list_definition AFTER UPDATE OF document,sha256 ON {ns}_executions
        BEGIN
            DELETE FROM {ns}_list_definitions WHERE id=NEW.id;
            DELETE FROM {ns}_list_results WHERE run_id IN (SELECT run_id FROM {ns}_stream_runs WHERE execution_id=NEW.id);
        END;
        CREATE TRIGGER IF NOT EXISTS {ns}_invalidate_list_result AFTER UPDATE OF result,sha256 ON {ns}_attempt_state
        BEGIN DELETE FROM {ns}_list_results WHERE run_id=NEW.run_id; END;
    """


def header(service, value):
    fields = ("id", "created_at", "name", "plan_id", "plan_name", "model_id", "protocol_id",
              "classification", "requested_cases", "model_ids")
    return {**{k: value[k] for k in fields if k in value}, **serial_identity(service.namespace, value["preflight"]),
            "protocol_expected_cases": value["plan"]["protocol_expected_cases"], "deviations": value["plan"]["deviations"],
            "retry_rule": value["contract"]["retry_rule"]}


def definition(service, value):
    fields = ("stream_id", "configuration_id", "task_id", "eval_seed", "requested_cases",
              "dimension", "difficulty", "robot", "suite")
    return {**header(service, value), "streams": [{k: row[k] for k in fields if k in row} for row in value["streams"]]}


def progress(service, result):
    return {"completed": result["status"] == "completed", **service.progress(result)}


def latest_attempts(db, ns, ids, *, compact):
    result = ("p.document AS progress,CASE WHEN p.run_id IS NULL THEN s.result END AS result"
              if compact else "s.result")
    join = f"LEFT JOIN {ns}_list_results p ON p.run_id=a.run_id" if compact else ""
    return db.execute(f"""
        WITH ranked AS (
            SELECT *,row_number() OVER (PARTITION BY execution_id,stream_id ORDER BY created_at DESC,run_id DESC) AS n
            FROM {ns}_stream_runs WHERE execution_id IN (SELECT value FROM json_each(?)))
        SELECT a.*,s.phase,s.sha256,{result} FROM ranked a
        LEFT JOIN {ns}_attempt_state s ON s.run_id=a.run_id {join} WHERE a.n=1
        """, (json.dumps(ids),)).fetchall()


def page(service, kind, *, plan_id, offset, limit):
    ns = service.namespace
    store = service.store
    where = "NOT EXISTS (SELECT 1 FROM evaluation_deletions d WHERE d.kind=? AND d.id=e.id)"
    args = [kind]
    if plan_id is not None:
        where += " AND coalesce(p.plan_id,json_extract(e.document,'$.plan_id'))=?"
        args.append(plan_id)
    sources = f"{ns}_executions e LEFT JOIN {ns}_list_definitions p ON p.id=e.id"
    # One WAL snapshot covers pagination, tombstones, and the latest attempts.
    # Read and decode independently of lifecycle mutations and the writer connection.
    uri = (store.directory / "platform.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        total = db.execute(f"SELECT COUNT(*) FROM {sources} WHERE {where}", args).fetchone()[0]
        entries = db.execute(f"""SELECT e.id,e.sha256,p.document AS summary,
            CASE WHEN p.id IS NULL THEN e.document END AS original FROM {sources}
            WHERE {where} ORDER BY e.created_at DESC,e.id DESC LIMIT ? OFFSET ?""", (*args, limit, offset)).fetchall()
        attempts = latest_attempts(db, ns, [row["id"] for row in entries], compact=True)
        # Old databases and imported evidence have no projection until their first read.
        originals = {row["id"]: row["original"] for row in entries if row["original"] is not None}
        missing = {a["execution_id"] for a in attempts if a["result"] is not None} - originals.keys()
        if missing:
            originals.update(db.execute(f"SELECT id,document FROM {ns}_executions WHERE id IN "
                                        "(SELECT value FROM json_each(?))", (json.dumps(sorted(missing)),)))
    hashes = {row["id"]: row["sha256"] for row in entries}
    frozen = {key: service.decode_definition(key, document, hashes[key]) for key, document in originals.items()}
    stream_index = {key: {s["stream_id"]: s for s in value["streams"]} for key, value in frozen.items()}
    latest = defaultdict(dict)
    legacy_results, legacy_definitions = [], []
    for a in attempts:
        key, stream_id, run_id = a["execution_id"], a["stream_id"], a["run_id"]
        summary = json.loads(a["progress"]) if a["progress"] is not None else {}
        if a["result"] is not None:
            summary = progress(service, service._result(a, frozen[key], stream_index[key][stream_id], run_id))
            legacy_results.append((json.dumps(summary), run_id, a["sha256"], a["result"], key, hashes[key], originals[key]))
        latest[key][stream_id] = (a, summary)

    items = []
    remote = service._remote_active_streams()
    empty = service.progress({})
    for entry in entries:
        key = entry["id"]
        if entry["summary"] is None:
            item = definition(service, frozen[key])
            legacy_definitions.append((item["plan_id"], json.dumps(item), key, hashes[key], originals[key]))
        else:
            item = json.loads(entry["summary"])
        active_count = 0
        for stream in item["streams"]:
            attempt, metrics = latest[key].get(stream["stream_id"], (None, {}))
            active = service._active(attempt, remote)
            active_count += int(active)
            stream.update(metrics or empty, results_complete=bool(attempt and attempt["status"] == "succeeded"
                          and not attempt["run_deleted"] and not active and metrics.get("completed")))
        item.update(active_streams=active_count, results_complete=all(s["results_complete"] for s in item["streams"]))
        item = service.aggregate(item)
        item.pop("streams")
        items.append(dict(item, deleted=False, deleted_at=None, **service.disclosure))
    if legacy_definitions or legacy_results:
        # Never install a projection for evidence modified after our read snapshot.
        with store.lock, store.db:
            store.db.executemany(f"INSERT OR IGNORE INTO {ns}_list_definitions "
                f"SELECT id,?,? FROM {ns}_executions WHERE id=? AND sha256=? AND document=?", legacy_definitions)
            store.db.executemany(f"INSERT OR IGNORE INTO {ns}_list_results "
                f"SELECT run_id,? FROM {ns}_attempt_state WHERE run_id=? AND sha256=? AND result=? AND EXISTS "
                f"(SELECT 1 FROM {ns}_executions WHERE id=? AND sha256=? AND document=?)", legacy_results)
    return {"items": items, "total": total, "offset": offset, "limit": limit}
