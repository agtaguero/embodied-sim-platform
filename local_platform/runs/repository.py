"""SQLite run records, logs, pagination and deletion."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
import shutil
import threading
import uuid
from weakref import WeakValueDictionary
from fastapi import HTTPException
from local_platform.persistence.domain import connect_domain, has_table, local_schema
from local_platform.evaluation_protocols import digest
from local_platform.native.serial_identity import SERIAL_CHECKPOINTS, serial_identity
from .codec import encode, now
from .constants import TERMINAL, WORKER_SCRIPT


class Store:
    def __init__(self, directory: Path, *, database=None):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._submission_locks = WeakValueDictionary()
        self.db = database if database is not None else connect_domain(directory / "platform.sqlite3", "runs")


        local_schema(self.db, """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL,
                created_at TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS benchmark_batches (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL,
                idempotency_key TEXT UNIQUE, request_sha256 TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS logs (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES runs(id),
                time TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS logs_run ON logs(run_id, cursor);
            CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS idempotency (
                key TEXT PRIMARY KEY, digest TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id)
            );
        """)
        self.db.commit()

    @contextmanager
    def read_transaction(self):
        """Keep counts, members and the selected page on the same database snapshot."""
        with self.lock:
            own = not self.db.in_transaction
            if own:
                self.db.execute("BEGIN")
            try:
                yield
            finally:
                if own:
                    self.db.rollback()

    def public_runs(self, records):
        runs = [{k: v for k, v in row.items() if not k.startswith("_")} for row in records]
        for namespace, checkpoint in SERIAL_CHECKPOINTS.items():
            execution_key = f"{namespace}_execution_id"
            legacy = [run for run in runs if run.get("source_kind") == namespace + "_native"
                      and run.get("model_id") == checkpoint and not run.get("checkpoint_id") and run.get(execution_key)]
            if not legacy:
                continue
            ids = sorted({run[execution_key] for run in legacy})
            with self.lock:
                definitions = self.db.execute(f"SELECT id,document,sha256 FROM {namespace}_executions "
                    "WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)).fetchall()
            identities = {}
            for row in definitions:
                frozen = json.loads(row["document"])
                if frozen["id"] == row["id"] and digest(frozen) == row["sha256"]:
                    identities[row["id"], row["sha256"]] = serial_identity(namespace, frozen["preflight"])
            for run in legacy:
                binding = run.get("execution_binding", {}).get(f"{namespace}_definition_sha256")
                run.update(identities.get((run[execution_key], binding), {}))
        return runs

    def public(self, run: dict) -> dict:
        return self.public_runs([run])[0]

    def get(self, run_id: str, private=False) -> dict:
        with self.lock:
            row = self.db.execute("SELECT payload FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "运行不存在")
        value = json.loads(row[0])
        return value if private else self.public(value)

    def list(self, limit=200) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT payload FROM runs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return self.public_runs(json.loads(row[0]) for row in rows)

    def benchmark_previews(self, benchmark, task_id, origin):
        with self.lock:
            rows = self.db.execute(
                "SELECT payload FROM runs WHERE json_extract(payload, '$.submission_origin')=? "
                "AND json_extract(payload, '$.benchmark_id')=? AND json_extract(payload, '$.task_id')=? "
                "ORDER BY created_at DESC, id DESC LIMIT 8", (origin, benchmark, task_id),
            ).fetchall()
        return self.public_runs(json.loads(row[0]) for row in rows)

    def page(self, page: int, page_size: int, status: str, query: str) -> dict:
        clauses, values = [], []
        if status != "all":
            clauses.append("status=?")
            values.append(status)
        if query.strip():
            # instr treats %, _ and quotes as ordinary search text, not SQL patterns.
            clauses.append("instr(lower(id || ' ' || json_extract(payload, '$.benchmark_id') || ' ' || json_extract(payload, '$.task_id')), lower(?)) > 0")
            values.append(query.strip())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.lock:
            total = self.db.execute("SELECT COUNT(*) FROM runs" + where, values).fetchone()[0]
            total_pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, total_pages)
            rows = self.db.execute("SELECT payload FROM runs" + where + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                                   [*values, page_size, (page - 1) * page_size]).fetchall()
        return {"items": self.public_runs(json.loads(row[0]) for row in rows), "total": total,
                "page": page, "page_size": page_size, "total_pages": total_pages}

    def delete(self, run_id: str):
        """Called with the manager's execution barrier held, after workers exit."""
        with self.lock:
            run = self.get(run_id)
            if run["status"] not in TERMINAL:
                raise HTTPException(409, "只能删除已结束的运行，请先停止运行")
            root = self.directory / "runs"
            folder = root / run_id
            if (run_id in {".", ".."} or Path(run_id).name != run_id or root.is_symlink()
                    or folder.is_symlink() or folder.resolve().parent != root.resolve()):
                raise HTTPException(409, "运行数据目录无效，无法删除")
            # Retain each batch's original denominator and idempotency identity.
            # Removed members must never make a partial evaluation look complete.
            batches = []
            for table in ("benchmark_batches", "evaluation_batches"):
                if not has_table(self.db,table):
                    continue
                rows = self.db.execute(f"SELECT id,payload FROM {table} WHERE EXISTS (SELECT 1 FROM json_each({table}.payload, '$.run_ids') WHERE value=?)", (run_id,)).fetchall()
                for row in rows:
                    batch = json.loads(row["payload"])
                    batch["run_ids"].remove(run_id)
                    batch["deleted_tasks"] = batch.get("deleted_tasks", 0) + 1
                    batches.append((table, row["id"], encode(batch)))
            try:
                with self.db:
                    for table, identifier, payload in batches:
                        self.db.execute(f"UPDATE {table} SET payload=? WHERE id=?", (payload, identifier))
                    self.db.execute("DELETE FROM logs WHERE run_id=?", (run_id,))
                    self.db.execute("DELETE FROM idempotency WHERE run_id=?", (run_id,))
                    self.db.execute("DELETE FROM runs WHERE id=?", (run_id,))
                    if folder.exists():
                        shutil.rmtree(folder)
            except OSError as exc:
                # Roll back all database changes so failed cleanup remains visible
                # and can be retried even if some files were already removed.
                raise HTTPException(409, "本地运行数据未能完全删除，运行记录已保留，请检查文件权限后重试") from exc

    def summary(self) -> dict[str, int]:
        with self.lock:
            counts = dict(self.db.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall())
        return {"total_runs": sum(counts.values()), "completed_runs": counts.get("succeeded", 0),
                "active_runs": counts.get("queued", 0) + counts.get("running", 0)}

    @staticmethod
    def new_run(spec: dict, config: dict, binding: dict | None, *, created_at: str | None = None, **fields) -> dict:
        """The frozen record of a queued run; every creation path stores this shape."""
        run = dict(spec, **fields, id=uuid.uuid4().hex[:16], status="queued", created_at=created_at or now(),
                   started_at=None, finished_at=None, completed_episodes=0,
                   progress=0, error=None, result=None, _runtime_config=config,
                   execution_binding=binding,
                   _command_prefix=[binding["python"], "-u", str(WORKER_SCRIPT)] if binding else None,
                   _expected_versions=dict(binding["versions"]) if binding else None)
        if spec.get("purpose") == "model_evaluation":
            run["_policy_epoch"] = uuid.uuid4().hex
        return run

    def idempotent_run(self, key, spec, *, submission_origin="run"):
        if key is None:
            return None
        with self.lock:
            row = self.db.execute("SELECT digest,run_id FROM idempotency WHERE key=?", (key,)).fetchone()
            if row is None:
                return None
            if row["digest"] != self._request_digest(spec):
                raise HTTPException(409, "同一幂等键不能用于不同运行配置")
            run = self.get(row["run_id"])
            # Old rows have no trusted origin. Preserve their exact keyed replay.
            if run.get("submission_origin", submission_origin) != submission_origin:
                raise HTTPException(409, "同一幂等键不能跨运行入口使用")
            return run

    @staticmethod
    def _request_digest(spec):
        return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()

    @contextmanager
    def submission_lock(self, kind, key):
        """Coalesce keyed preflights without holding the runs writer transaction."""
        if key is None:
            yield
            return
        with self.lock:
            gate = self._submission_locks.setdefault((kind, key), threading.Lock())
        with gate:
            if getattr(self.db, "dialect", None) == "postgresql":
                with self.db.sessions.keyed(kind + ":" + key, 917) as check:
                    yield check
            else:
                yield

    @contextmanager
    def write_transaction(self):
        with self.lock:
            if getattr(self.db, "dialect", None) == "postgresql":
                with self.db:
                    yield
            elif self.db.in_transaction:
                self.db.execute("SAVEPOINT run_write")
                try:
                    yield
                except BaseException:
                    self.db.execute("ROLLBACK TO run_write")
                    raise
                finally:
                    self.db.execute("RELEASE run_write")
            else:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    yield

    def create(self, spec: dict, config: dict, key: str | None, binding: dict | None = None, *,
               submission_origin="run") -> tuple[dict, bool]:
        with self.write_transaction():
            existing = self.idempotent_run(key, spec, submission_origin=submission_origin)
            if existing is not None:
                return existing, False
            run = self.new_run(spec, config, binding, submission_origin=submission_origin)
            self.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], run["status"], run["created_at"], encode(run)))
            if key:
                self.db.execute("INSERT INTO idempotency VALUES(?,?,?)", (key, self._request_digest(spec), run["id"]))
            return self.public(run), True

    def update(self, run_id: str, **changes) -> dict:
        with self.write_transaction():
            run = self.get(run_id, private=True)
            if run["status"] in TERMINAL:
                return self.public(run)
            run.update(changes)
            self.db.execute("UPDATE runs SET status=?,payload=? WHERE id=?", (run["status"], encode(run), run_id))
            return self.public(run)

    def log(self, run_id: str, message: str, level="info"):
        with self.lock, self.db:
            self.db.execute("INSERT INTO logs(run_id,time,level,message) VALUES(?,?,?,?)", (run_id, now(), level, message[:16000]))

    def logs(self, run_id: str, cursor=0) -> dict:
        self.get(run_id)
        with self.lock:
            rows = self.db.execute("SELECT cursor,time,level,message FROM logs WHERE run_id=? AND cursor>? ORDER BY cursor LIMIT 2000", (run_id, cursor)).fetchall()
        return {"lines": [dict(row) for row in rows], "cursor": rows[-1]["cursor"] if rows else cursor}

    def recover(self):
        with self.lock:
            rows = self.db.execute("SELECT id FROM runs WHERE status NOT IN ('succeeded','failed','cancelled')").fetchall()
        for row in rows:
            self.update(row[0], status="failed", finished_at=now(), error="控制服务已重启，原运行中断。请新建运行；不会自动重复执行。")
            self.log(row[0], "服务重启：未完成运行标记为中断", "warning")
